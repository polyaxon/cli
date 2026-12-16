import os
from typing import Any, Dict, Optional, Tuple

from polyaxon._client.run import UPLOAD_SKIPPED, RunClient
from polyaxon._flow.run.enums import V1RunPending
from polyaxon._sdk.schemas.v1_run import V1Run
from polyaxon._utils.cli_constants import DEFAULT_SYMLINK_MODE


# The run status when an upload request raises; the caller reports the error itself.
UPLOAD_FAILED_MESSAGE = (
    "Operation failed uploading artifacts. Check CLI output for details."
)


def get_build(run: V1Run) -> Optional[Dict[str, Any]]:
    """The builder a run waits on: it takes the run's upload."""
    if run.pending == V1RunPending.BUILD and run.settings and run.settings.build:
        return run.settings.build
    return None


def upload_path(
    client: RunClient,
    path_from: Optional[str],
    path_to: Optional[str],
    symlink_mode: str = DEFAULT_SYMLINK_MODE,
    symlink_report_limit: int = 20,
    agent: Optional[str] = None,
    ignore_agent_host: bool = False,
) -> Optional[Tuple[str, str]]:
    """Uploads a file or a folder to the run's artifacts.

    Returns None on success, otherwise the failure's reason and message.
    Request errors propagate.
    """
    is_file = os.path.isfile(path_from) if path_from else False
    if is_file:
        response = client.upload_artifact(
            filepath=path_from,
            path=path_to,
            overwrite=True,
            agent=agent,
            ignore_agent_host=ignore_agent_host,
        )
    else:
        response = client.upload_artifacts_dir(
            dirpath=path_from,
            path=path_to,
            overwrite=True,
            relative_to=path_from,
            agent=agent,
            ignore_agent_host=ignore_agent_host,
            symlink_mode=symlink_mode,
            symlink_report_limit=symlink_report_limit,
        )

    if not is_file and response is UPLOAD_SKIPPED:
        return "UploadEmpty", (
            "Upload is empty: no files selected from `{}` "
            "with symlink mode `{}`. Check that the folder contains files and "
            "that ignore rules do not exclude them. If the folder contains "
            "symlinks, use --symlink-mode resolve-safe (`symlinkMode` in a "
            "polyaxonfile, `symlink_mode` in `@op`) to include targets within the "
            "upload folder, or "
            "--symlink-mode resolve-all only if you intend to include targets "
            "outside it."
        ).format(path_from or ".", symlink_mode)
    if response and response.status_code == 200:
        return None
    message = "Error uploading artifacts."
    if response is not None:
        message += " Status: {}. Error: {}.".format(
            response.status_code, response.content
        )
    else:
        message += " No upload response was received."
    return "OperationCli", message
