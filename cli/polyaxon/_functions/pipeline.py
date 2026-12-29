import asyncio
from contextlib import contextmanager
from pathlib import Path
import threading
from typing import Dict, Iterator, Optional, Tuple, Union

from clipped.utils.enums import get_enum_value
from clipped.utils.hashing import hash_value
from polyaxon import settings
from polyaxon._client.client import PolyaxonClient
from polyaxon._client.run import RunClient
from polyaxon._constants.metadata import META_CALL_KEY, META_CONCURRENCY
from polyaxon._env_vars.getters.run import get_run_info
from polyaxon._flow.component.component import V1Component
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._flow.run.enums import V1PipelineKind, V1RunKind
from polyaxon._functions.exceptions import PipelineError, SourceError
from polyaxon._functions.runs import get_client, list_runs, upload_mounts
from polyaxon._schemas.lifecycle import V1Statuses
from polyaxon.logger import logger
from traceml import tracking
from traceml.tracking.run import Run


# Guards `_pod_pipeline`, and `_local_pipeline` and its calls
_pipeline_lock = threading.Lock()
# In a pod, the first remote call looks up its run's pipeline
_pod_pipeline: Optional["PodPipeline"] = None
# On a laptop, the pipeline of the op calls running in the process (#2185). A
# process global, as `_importing_ref`: the threads they start join it too.
_local_pipeline: Optional["LocalPipeline"] = None


class Pipeline:
    """Share one lookup or local upload across concurrent remote calls."""

    def __init__(self):
        self._lock = threading.Lock()
        # `(pipeline, upstream)` once started; `(None, None)`: runs are standalone
        self._result: Optional[Tuple[Optional[str], Optional[str]]] = None
        self._error: Optional[Union[SourceError, PipelineError]] = None

    def join(self) -> Tuple[Optional[str], Optional[str]]:
        """Returns `(pipeline, upstream)` for a remote call, or `(None, None)`
        when the run is standalone."""
        with self._lock:
            if self._error:
                # A fresh traceback: each raise would add to the last one
                raise self._error.with_traceback(None)
            if self._result is None:
                try:
                    self._result = self._start()
                except (SourceError, PipelineError) as e:
                    self._error = e
                    raise
            return self._result

    def _start(self) -> Tuple[Optional[str], Optional[str]]:
        raise NotImplementedError


class PodPipeline(Pipeline):
    """A managed script can own a pipeline or join its caller's pipeline."""

    def __init__(self, api: PolyaxonClient):
        super().__init__()
        self._api = api
        self._previous: Dict[str, str] = {}
        self._counts: Dict[str, int] = {}

    def _start(self) -> Tuple[Optional[str], Optional[str]]:
        owner, project, run_uuid = get_run_info()
        run = self._api.runs_v1.get_run(owner, project, run_uuid)
        if run.pipeline:
            # A regular DAG, matrix or schedule op: its children stay standalone
            if run.pipeline.kind != V1PipelineKind.DAG:
                return None, None
            pipeline = self._api.runs_v1.get_run(owner, project, run.pipeline.uuid)
            if pipeline.runtime not in (V1RunKind.JOB, V1RunKind.SERVICE):
                return None, None
        elif run.kind != V1RunKind.DAG or run.runtime != V1RunKind.JOB:
            # Before the first call the server hasn't promoted this run yet. In a
            # notebook, the same call after a restart is a new one.
            return run_uuid, run_uuid

        # Snapshot before this attempt submits anything. A replacement keeps
        # the same key, so the last run in creation order wins.
        pipeline_uuid = run.pipeline.uuid if run.pipeline else run_uuid
        children = list_runs(get_client(pipeline_uuid), "upstream:{}".format(run_uuid))
        for child in children:
            key = (child.meta_info or {}).get(META_CALL_KEY)
            if key:
                self._previous[key] = child.uuid
        return pipeline_uuid, run_uuid

    def next_call(self, caller: str, content: V1Operation) -> Tuple[str, Optional[str]]:
        """The key of this call, and its run in an earlier attempt, if any."""
        # The upstream filter also finds runs that only read the caller's outputs.
        digest = hash_value([caller, content.to_json()], hash_length=None)
        with self._lock:
            number = self._counts.get(digest, 0)
            self._counts[digest] = number + 1
        key = f"{digest}:{number}"
        return key, self._previous.get(key)


class LocalPipeline(Pipeline):
    """The pipeline that the op calls running on a laptop share (#2185).

    The first call's tracking run owns the pipeline. It ends when the last
    call returns, or as soon as the first one fails.
    """

    def __init__(self, component: V1Component, concurrency: Optional[int] = None):
        super().__init__()
        self._component = component
        self._concurrency = concurrency
        self._mounts = component.get_resolved_mount()
        self._anchor: Optional[RunClient] = None
        # Why the anchor didn't start or ended: op calls that start then raise
        # it. Remote calls raise `_error`
        self._anchor_error: Optional[Exception] = None
        # The anchor's tracking run, and the one `tracking` had before it
        self._run: Optional[Run] = None
        self._previous_run: Optional[Run] = None
        # Under `_pipeline_lock`, not `_lock`: op calls start and end while the
        # first remote call uploads the code
        self.calls = 0

    def start(self):
        """Creates, starts and tracks the anchor, once. Every call waits for it."""
        with self._lock:
            self._start_anchor()
            if not self._run:
                self._previous_run = tracking.TRACKING_RUN
                # The worker's call: in a pod, the env turns collection on
                self._run = tracking.init(
                    owner=self._anchor.owner,
                    project=self._anchor.project,
                    run_uuid=self._anchor.run_uuid,
                    collect_artifacts=True,
                )

    def restore_tracking(self):
        """Gives `tracking` back the run it had before the anchor's."""
        if self._run:
            tracking.TRACKING_RUN = self._previous_run

    def _start_anchor(self):
        # Under `_lock`: from `start`, and from `join` for a remote call made
        # outside the op calls
        if self._anchor_error:
            raise self._anchor_error.with_traceback(None)
        if self._anchor:
            return
        try:
            anchor = get_client()
            mount = self._component.mount
            if self._mounts:
                sources = (Path(m.path_from or ".") for m in self._mounts)
                if any(p.is_absolute() or ".." in p.parts for p in sources):
                    # Keep local calls usable without sending laptop paths.
                    self._mounts = mount = None
            # Only what its children take from it, their queue and code. The
            # call runs here: its container, hooks or approval don't apply
            component = V1Component(
                name=self._component.name,
                queue=self._component.queue,
                mount=mount,
                run={"kind": V1RunKind.JOB},
            )
            anchor.create(
                name=component.name,
                content=V1Operation(component=component),
                is_managed=False,
                meta_info=(
                    {META_CONCURRENCY: self._concurrency} if self._concurrency else None
                ),
            )
        except Exception as e:
            self._anchor_error = e
            raise
        # Kept even if it doesn't start, so that `end` ends it
        self._anchor = anchor
        try:
            anchor.log_status(V1Statuses.RUNNING, async_req=False)
        except Exception as e:
            self._anchor_error = PipelineError(
                "Run `{}` of `{}` didn't start: {}.".format(
                    anchor.run_uuid, self._component.name, type(e).__name__
                ),
                run_uuid=anchor.run_uuid,
            )
            raise self._anchor_error from e

    def _start(self) -> Tuple[Optional[str], Optional[str]]:
        self._start_anchor()
        anchor = self._anchor
        if self._mounts is None:
            raise SourceError(
                "Nested calls require mount sources relative to the working folder.",
                run_uuid=anchor.run_uuid,
            )
        if self._mounts:
            upload_mounts(
                anchor, self._mounts, self._component.symlink_mode, local=True
            )
        return anchor.run_uuid, anchor.run_uuid

    def end(self, status: str, strict: bool = False):
        """Ends the anchor, once; the server then stops the pipeline's unfinished
        runs. Remote calls that join it later raise.

        `strict` raises if the anchor's status can't be written. Pass it only
        when no other error is already on its way to the caller.
        """
        with self._lock:
            ended = PipelineError(
                "`{}` {}: its pipeline ended.".format(
                    self._component.name, get_enum_value(status)
                ),
                run_uuid=self._anchor.run_uuid if self._anchor else None,
                status=status,
            )
            self._error = self._error or ended
            self._anchor_error = self._anchor_error or ended
            anchor, self._anchor = self._anchor, None
            if not anchor:
                return
            if self._run:
                try:
                    # A pod's exit hook: on a laptop nothing registers it, and
                    # `end()` doesn't flush a run that isn't new
                    self._run._wait(sync_artifacts=True)
                except Exception as e:
                    logger.warning(
                        "Could not upload the events of run `%s`: %s",
                        anchor.run_uuid,
                        type(e).__name__,
                    )
            try:
                anchor.log_status(status, async_req=False)
            except Exception as e:
                if strict:
                    raise PipelineError(
                        "`{}` returned, but ending its run `{}` failed: {}. Stop the "
                        "run to end its pipeline.".format(
                            self._component.name, anchor.run_uuid, type(e).__name__
                        ),
                        run_uuid=anchor.run_uuid,
                    ) from e
                logger.warning(
                    "Could not end run `%s`: %s", anchor.run_uuid, type(e).__name__
                )


def is_recorded() -> bool:
    """Whether a local call is a run. Managed pods already have one; offline and
    NO_OP calls are plain Python."""
    return not (
        settings.CLIENT_CONFIG.is_managed
        or settings.CLIENT_CONFIG.no_op
        or settings.CLIENT_CONFIG.is_offline
    )


@contextmanager
def local_call(
    component: V1Component, concurrency: Optional[int] = None
) -> Iterator[Optional[Run]]:
    """Share the first local call's tracking run until all calls exit."""
    global _local_pipeline
    if not is_recorded():
        yield
        return
    with _pipeline_lock:
        pipeline = _local_pipeline
        first = pipeline is None
        if first:
            pipeline = _local_pipeline = LocalPipeline(component, concurrency)
        pipeline.calls += 1
    status = V1Statuses.FAILED
    try:
        pipeline.start()
        yield pipeline._run if first else None
        status = V1Statuses.SUCCEEDED
    except (KeyboardInterrupt, asyncio.CancelledError):
        # In an `async def`, Ctrl-C cancels the call
        status = V1Statuses.STOPPED
        raise
    finally:
        failed = status != V1Statuses.SUCCEEDED
        if first and failed:
            # Stop the pipeline now, even if other calls still run
            pipeline.end(status)
        with _pipeline_lock:
            pipeline.calls -= 1
            last = not pipeline.calls
            if last:
                _local_pipeline = None
                # With the detach: a call that starts next tracks its own run
                pipeline.restore_tracking()
        if last:
            # Does nothing if the first call ended it. Raises only if this call
            # returned.
            pipeline.end(V1Statuses.SUCCEEDED, strict=not failed)


def get_local_pipeline() -> Optional[LocalPipeline]:
    """The pipeline of the op calls running on this laptop, if any."""
    return _local_pipeline


def get_pipeline(
    client: RunClient, local: Optional[LocalPipeline]
) -> Optional[Pipeline]:
    global _pod_pipeline
    if not settings.CLIENT_CONFIG.is_managed:
        return local
    with _pipeline_lock:
        if _pod_pipeline is None:
            _pod_pipeline = PodPipeline(client.client)
        return _pod_pipeline
