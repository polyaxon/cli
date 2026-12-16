from contextlib import contextmanager
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from clipped.utils.enums import get_enum_value
from polyaxon import settings
from polyaxon._client.client import PolyaxonClient
from polyaxon._client.run import RunClient
from polyaxon._constants.metadata import META_ANCHOR
from polyaxon._env_vars.getters.run import get_run_info
from polyaxon._flow.component.component import V1Component
from polyaxon._flow.run.enums import V1PipelineKind, V1RunPending
from polyaxon._functions.exceptions import PipelineError, SourceError, WaitTimeout
from polyaxon._functions.runs import (
    get_client,
    get_reason,
    set_status,
    upload_mounts,
    wait_for_done,
)
from polyaxon._schemas.lifecycle import LifeCycle, V1Statuses
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon.logger import logger
from traceml import tracking
from traceml.tracking.run import Run


PIPELINE_START_TIMEOUT = 300
# Guards `_pod_pipeline`, and `_local_pipeline` and its calls
_pipeline_lock = threading.Lock()
# `pipeline=` of the op whose call creates the pipeline: in a pod, the op the
# worker loaded
_pipeline_settings: Dict[str, Any] = {}
# In a pod, its run's pipeline: the first remote call creates it
_pod_pipeline: Optional["PodPipeline"] = None
# On a laptop, the pipeline of the op calls running in the process (#2185). A
# process global, as `_importing_ref`: the threads they start join it too.
_local_pipeline: Optional["LocalPipeline"] = None


def set_pipeline_settings(settings: Dict[str, Any]):
    global _pipeline_settings
    _pipeline_settings = settings


def _get_holder_content(
    settings: Dict[str, Any], mounts: List[V1Mount]
) -> Dict[str, Any]:
    """A manual pipeline with the owning op's `queue` and `concurrency`, if set,
    and the mounts its runs pick their code from."""
    content = {"run": {"kind": "dag"}}
    if "queue" in settings:
        content["queue"] = settings["queue"]
    if "concurrency" in settings:
        content["run"]["concurrency"] = settings["concurrency"]
    if mounts:
        content["mount"] = [mount.to_dict() for mount in mounts]
    return content


def _wait_for_pipeline(holder: RunClient):
    """Waits until the pipeline runs. By then its anchor has joined it, so the
    anchor may end; and a pipeline that can't start has failed before any of its
    runs is created."""
    try:
        status, conditions = wait_for_done(
            holder,
            PIPELINE_START_TIMEOUT,
            statuses={V1Statuses.RUNNING} | LifeCycle.DONE_VALUES,
        )
    except WaitTimeout as e:
        status, conditions = e.status, []
    if status == V1Statuses.RUNNING:
        return
    reason = get_reason(conditions)
    raise PipelineError(
        "Pipeline `{}` didn't start (last status `{}`){}".format(
            holder.run_uuid,
            get_enum_value(status),
            ": {}".format(reason) if reason else ".",
        ),
        run_uuid=holder.run_uuid,
        status=status,
    )


def _create_pipeline(
    name: str,
    anchor: str,
    pipeline_settings: Dict[str, Any],
    mounts: List[V1Mount],
    symlink_mode: Optional[str] = None,
) -> str:
    """Creates the pipeline that `anchor` joins, uploads its runs' code, and
    returns the pipeline's uuid once it runs.

    After the pipeline exists, every failure raises `SourceError` or
    `PipelineError`. Callers keep that error and don't create a second
    pipeline: the anchor may have joined the first.
    """
    holder = get_client()
    holder.create(
        name=name,
        content=_get_holder_content(pipeline_settings, mounts),
        meta_info={META_ANCHOR: anchor},
        pending=V1RunPending.UPLOAD if mounts else None,
    )
    try:
        if mounts:
            upload_mounts(holder, mounts, symlink_mode)
            holder.approve()
        _wait_for_pipeline(holder)
    except (SourceError, PipelineError):
        raise
    except Exception as e:
        raise PipelineError(
            "Pipeline `{}` didn't start: {}.".format(holder.run_uuid, type(e).__name__),
            run_uuid=holder.run_uuid,
        ) from e
    return holder.run_uuid


class Pipeline:
    """A manual pipeline that remote calls join; the first one starts it.

    Once the pipeline exists, a failure is kept: the anchor may have joined it,
    so later remote calls raise that error instead of creating another. Errors
    before that, like a failed lookup, aren't kept: the next remote call tries
    again.
    """

    def __init__(self, settings: Dict[str, Any]):
        self._settings = settings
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
    """A pod's pipeline (#2182): the manual pipeline its run is in, or a new one
    its run anchors. Any managed script has one, not only `fn worker`'s."""

    def __init__(self, api: PolyaxonClient, settings: Dict[str, Any]):
        super().__init__(settings)
        self._api = api

    def _start(self) -> Tuple[Optional[str], Optional[str]]:
        owner, project, run_uuid = get_run_info()
        run = self._api.runs_v1.get_run(owner, project, run_uuid)
        if not run.pipeline:
            # Its first nested call: the run anchors a new pipeline
            pipeline = _create_pipeline(run.name, run_uuid, self._settings, [])
            return pipeline, run_uuid
        # A regular DAG, matrix or schedule op: its children stay standalone
        if run.pipeline.kind != V1PipelineKind.DAG:
            return None, None
        pipeline = self._api.runs_v1.get_run(owner, project, run.pipeline.uuid)
        if not (pipeline.meta_info or {}).get(META_ANCHOR):
            return None, None
        return run.pipeline.uuid, run_uuid


class LocalPipeline(Pipeline):
    """The pipeline that the op calls running on a laptop share (#2185).

    The first call gives its settings and code, and the anchor, a run for that
    call, starts with it. The first remote call creates the pipeline. The
    pipeline ends when the last call does, or as soon as the first one fails.
    """

    def __init__(self, component: V1Component, settings: Dict[str, Any]):
        super().__init__(settings)
        self._component = component
        self._anchor: Optional[RunClient] = None
        # Why the anchor didn't start or ended: op calls that start then raise
        # it. Remote calls raise `_error`
        self._anchor_error: Optional[Exception] = None
        # The anchor's tracking run, and the one `tracking` had before it
        self._run: Optional[Run] = None
        self._previous_run: Optional[Run] = None
        # Under `_pipeline_lock`, not `_lock`: op calls start and end while the
        # first remote call creates the runs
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
            anchor.create(name=self._component.name, is_managed=False)
        except Exception as e:
            self._anchor_error = e
            raise
        # Kept even if it doesn't start, so that `end` ends it
        self._anchor = anchor
        try:
            set_status(anchor, V1Statuses.RUNNING)
        except Exception as e:
            # A pipeline counts its anchor against its concurrency only while
            # it runs: no pipeline without it
            self._anchor_error = PipelineError(
                "Run `{}` of `{}` didn't start: {}.".format(
                    anchor.run_uuid, self._component.name, type(e).__name__
                ),
                run_uuid=anchor.run_uuid,
            )
            raise self._anchor_error from e

    def _start(self) -> Tuple[Optional[str], Optional[str]]:
        self._start_anchor()
        anchor = self._anchor.run_uuid
        pipeline = _create_pipeline(
            self._component.name,
            anchor,
            self._settings,
            self._component.get_resolved_mount(),
            self._component.symlink_mode,
        )
        return pipeline, anchor

    def end(self, status: str, strict: bool = False):
        """Ends the anchor, once; the server then stops the pipeline's unfinished
        runs. After a failure, later remote calls raise; else they're standalone.

        `strict` raises if the anchor's status can't be written. Pass it only
        when no other error is already on its way to the caller.
        """
        with self._lock:
            if status != V1Statuses.SUCCEEDED:
                ended = PipelineError(
                    "`{}` {}: its pipeline ended.".format(
                        self._component.name, get_enum_value(status)
                    ),
                    run_uuid=self._result[0] if self._result else None,
                    status=status,
                )
                self._error = self._error or ended
                self._anchor_error = self._anchor_error or ended
            self._result = (None, None)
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
                set_status(anchor, status)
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


@contextmanager
def local_call(
    component: V1Component, pipeline_settings: Dict[str, Any]
) -> Iterator[Optional[Run]]:
    """Wraps an op's call. On a laptop, the call joins the anchor and the
    pipeline of the calls already running, or starts new ones; the call that
    starts them gets the anchor's tracking run. In a pod, it does nothing: the
    pod's run anchors the pipeline. With NO_OP or offline, it does nothing
    either: remote calls raise `OfflineError`."""
    global _local_pipeline
    if (
        settings.CLIENT_CONFIG.is_managed
        or settings.CLIENT_CONFIG.no_op
        or settings.CLIENT_CONFIG.is_offline
    ):
        yield
        return
    with _pipeline_lock:
        pipeline = _local_pipeline
        first = pipeline is None
        if first:
            pipeline = _local_pipeline = LocalPipeline(component, pipeline_settings)
        pipeline.calls += 1
    status = V1Statuses.FAILED
    try:
        pipeline.start()
        yield pipeline._run if first else None
        status = V1Statuses.SUCCEEDED
    except KeyboardInterrupt:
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


def get_pipeline(client: RunClient) -> Tuple[Optional[str], Optional[str]]:
    """Returns `(pipeline, upstream)` for a remote call, or `(None, None)` when
    the run is standalone. In a pod, the pipeline is its run's; on a laptop, the
    running op calls'."""
    global _pod_pipeline
    if not settings.CLIENT_CONFIG.is_managed:
        pipeline = _local_pipeline
        return pipeline.join() if pipeline else (None, None)
    with _pipeline_lock:
        if _pod_pipeline is None:
            _pod_pipeline = PodPipeline(client.client, _pipeline_settings)
        pipeline = _pod_pipeline
    return pipeline.join()
