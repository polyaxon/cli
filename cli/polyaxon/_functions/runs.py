from pathlib import PurePosixPath
import time
from typing import List, Optional, Tuple

from clipped.utils.enums import get_enum_value
from polyaxon import settings
from polyaxon._client.run import RunClient
from polyaxon._client.uploads import UPLOAD_FAILED_MESSAGE, upload_path
from polyaxon._constants.globals import LOCAL_UPLOAD_ROOT
from polyaxon._env_vars.getters.run import get_run_info
from polyaxon._functions.exceptions import SourceError, WaitTimeout
from polyaxon._schemas.lifecycle import LifeCycle, V1StatusCondition, V1Statuses
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon._utils.cli_constants import DEFAULT_SYMLINK_MODE
from polyaxon.exceptions import ApiException, PolyaxonClientException
from polyaxon.logger import logger


RETRYABLE_STATUSES = {500, 502, 503, 504}
STATUS_WRITE_RETRIES = 2


def _is_retryable(error: PolyaxonClientException) -> bool:
    cause = error.__cause__
    return isinstance(cause, ApiException) and cause.status in RETRYABLE_STATUSES


def wait_for_done(
    client: RunClient,
    wait_timeout: Optional[float],
) -> Tuple[str, List[V1StatusCondition]]:
    """Poll until a terminal status without sleeping past the deadline."""
    deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
    status, conditions = None, []
    while True:
        try:
            status, conditions = client.get_statuses()
        except PolyaxonClientException as e:
            if not _is_retryable(e):
                raise
        if status and LifeCycle.is_done(status):
            return status, list(conditions or [])
        interval = settings.CLIENT_CONFIG.watch_interval
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WaitTimeout(
                    "Stopped waiting for run `{}` (last status `{}`); it keeps "
                    "running.".format(client.run_uuid, get_enum_value(status)),
                    run_uuid=client.run_uuid,
                    status=status,
                )
            interval = min(interval, remaining)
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


def set_status(
    client: RunClient,
    status: str,
    reason: str = "PolyaxonClient",
    message: Optional[str] = None,
):
    """Synchronously, on the platform client: the process may exit right after.
    A server error is retried, with the same condition."""
    condition = V1StatusCondition.get_condition(
        type=status, status="True", reason=reason, message=message
    )
    for retries_left in reversed(range(STATUS_WRITE_RETRIES + 1)):
        try:
            client.client.runs_v1.create_run_status(
                client.owner,
                client.project,
                client.run_uuid,
                body={"condition": condition},
            )
            return
        except ApiException as e:
            if not retries_left or e.status not in RETRYABLE_STATUSES:
                raise
        time.sleep(settings.CLIENT_CONFIG.watch_interval)


def _mark_failed(client: RunClient, reason: str, message: str):
    # Best effort, on the platform client: `SourceError` tells the caller the run
    # failed, and the uploader may point at an agent that's down.
    try:
        set_status(client, V1Statuses.FAILED, reason, message)
    except Exception as e:
        logger.warning("Could not mark the run failed: %s", type(e).__name__)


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
                _mark_failed(client, "OperationCli", UPLOAD_FAILED_MESSAGE)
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
            if not local:
                _mark_failed(client, *failure)
            raise SourceError(failure[1], run_uuid=client.run_uuid)
