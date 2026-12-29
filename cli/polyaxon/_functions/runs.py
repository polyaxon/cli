from pathlib import PurePosixPath
import time
from typing import Any, List, Optional, Tuple

from clipped.utils.enums import get_enum_value
from polyaxon import settings
from polyaxon._client.run import RunClient
from polyaxon._client.uploads import UPLOAD_FAILED_MESSAGE, upload_path
from polyaxon._constants.globals import LOCAL_UPLOAD_ROOT
from polyaxon._env_vars.getters.run import get_run_info
from polyaxon._functions.exceptions import SourceError, WaitTimeout
from polyaxon._schemas.lifecycle import LifeCycle, V1StatusCondition
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon._sdk.retry import retry_deadline
from polyaxon._utils.cli_constants import DEFAULT_SYMLINK_MODE
from polyaxon.exceptions import PolyaxonClientException
from polyaxon.logger import logger


# Runs listed per request
PAGE_SIZE = 100


class Wait:
    """A wait for a run's terminal status; the caller sleeps between the polls."""

    def __init__(self, client: RunClient, timeout: Optional[float]):
        self._client = client
        self._deadline = None if timeout is None else time.monotonic() + timeout
        self.status: Optional[str] = None
        self.conditions: List[V1StatusCondition] = []

    def poll(self) -> Optional[float]:
        """Returns how long to sleep before the next poll, never past the deadline,
        or `None` once the run is done."""
        with retry_deadline(self._deadline):
            status, conditions = self._client.get_statuses()
        self.status, self.conditions = status, list(conditions or [])
        if self.status and LifeCycle.is_done(self.status):
            return None
        interval = settings.CLIENT_CONFIG.watch_interval
        if self._deadline is None:
            return interval
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise WaitTimeout(
                "Stopped waiting for run `{}` (last status `{}`); it keeps "
                "running.".format(self._client.run_uuid, get_enum_value(self.status)),
                run_uuid=self._client.run_uuid,
                status=self.status,
            )
        return min(interval, remaining)


def wait_for_done(
    client: RunClient,
    wait_timeout: Optional[float],
) -> Tuple[str, List[V1StatusCondition]]:
    """Poll until a terminal status."""
    wait = Wait(client, wait_timeout)
    while True:
        interval = wait.poll()
        if interval is None:
            return wait.status, wait.conditions
        time.sleep(interval)


def get_reason(conditions: List[V1StatusCondition]) -> str:
    if not conditions:
        return ""
    last = conditions[-1]
    return ": ".join(part for part in (last.reason, last.message) if part)


def get_client(run_uuid: Optional[str] = None) -> RunClient:
    """In a pod, children go to the pod's project, not to a project saved in a
    `.polyaxon/` folder the image may carry."""
    if settings.CLIENT_CONFIG.is_managed:
        owner, project, _ = get_run_info()
        return RunClient(owner=owner, project=project, run_uuid=run_uuid)
    return RunClient(run_uuid=run_uuid)


def list_runs(client: RunClient, query: Optional[str] = None) -> List[Any]:
    """The runs of the client's pipeline, in the order they were created."""
    # A list defaults to the last month's runs
    query = ",".join(filter(None, ["created_at:_any_", query]))
    runs = []
    while True:
        page = client.list_children(
            query=query,
            sort="created_at",
            limit=PAGE_SIZE,
            offset=len(runs),
        )
        results = page.results or []
        runs += results
        if not results or len(runs) >= (page.count or 0):
            return runs


def get_previous_call(run_uuid: str, is_map: bool) -> Optional[RunClient]:
    """Attach or resume a matching call. Return None if it needs a new run."""
    client = get_client(run_uuid)
    # The caller may have spent hours on earlier calls since listing its runs.
    client.refresh_data()
    if LifeCycle.is_stopping(client.run_data.status):
        wait_for_done(client, None)
        client.refresh_data()
    run = client.run_data
    if not LifeCycle.is_done(run.status):
        return client
    if LifeCycle.succeeded(run.status):
        # A map can succeed with a stopped item, which still raises MapError.
        if (
            not is_map
            or not client.list_children(
                query="created_at:_any_,status:stopped", limit=1
            ).results
        ):
            return client

    if run.pending or run.original:
        return None
    if not is_map:
        # A call stopped before its first sync may lack even its uploaded code.
        # Its own client: listing points it at the agent, as uploading does
        tree = get_client(run_uuid).get_artifacts_tree()
        error = getattr(tree, "error", None)
        if error:
            logger.warning(
                "Could not list files for %s. Starting a new call. %s", run_uuid, error
            )
            return None
        if not tree.files and not tree.dirs:
            return None
    client.resume()
    return client


def upload_mounts(
    client: RunClient,
    mounts: List[V1Mount],
    symlink_mode: Optional[str],
    *,
    local: bool = False,
):
    """A local caller can catch an upload error and continue its tracking run."""
    # Its own client, as each `polyaxon ops upload` has: uploading points it at the
    # agent and loads the run's namespace and store, which the create response
    # lacks. Approving and waiting stay on the platform client.
    uploader = RunClient(
        owner=client.owner,
        project=client.project,
        run_uuid=client.run_uuid,
        manual_exceptions_handling=True,
    )
    for mount in mounts:
        destination = mount.path_to
        if local:
            path = mount.get_upload_path(mount.path_from or ".")
            if path is None:
                raise SourceError(
                    "Mount destination must stay inside the upload.",
                    run_uuid=client.run_uuid,
                )
            destination = str(PurePosixPath(LOCAL_UPLOAD_ROOT) / path)
        try:
            failure = upload_path(
                uploader,
                path_from=mount.path_from,
                path_to=destination,
                symlink_mode=symlink_mode or DEFAULT_SYMLINK_MODE,
            )
        except Exception as e:
            # The status reads as `polyaxon ops upload` writes it. The error keeps
            # a client error's message, such as the links the walk rejected, and
            # names other types only, because request errors carry the headers.
            if not local:
                client.log_failed(reason="OperationCli", message=UPLOAD_FAILED_MESSAGE)
            detail = (
                str(e).rstrip(".")
                if isinstance(e, PolyaxonClientException)
                else type(e).__name__
            )
            raise SourceError(
                "Uploading `{}` failed: {}.".format(mount.path_from, detail),
                run_uuid=client.run_uuid,
            ) from None
        if failure:
            reason, message = failure
            if not local:
                client.log_failed(reason=reason, message=message)
            raise SourceError(message, run_uuid=client.run_uuid)
