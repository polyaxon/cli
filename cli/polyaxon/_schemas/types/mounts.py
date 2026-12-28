from pathlib import PurePosixPath
import posixpath
from typing import Optional

from clipped.compact.pydantic import Field, StrictStr
from polyaxon._schemas.types.base import BaseTypeConfig


class V1Mount(BaseTypeConfig):
    """Mount specification for mapping local paths to run paths.

    Mounts are used by the CLI to upload local files or directories when
    submitting an operation. A mount can be declared as an object with `from`
    and `to` fields, or as a shorthand string in the form `from:to`.

    `to` specifies the destination directory and defaults to the run's
    artifacts root. Uploaded files keep their original names. You cannot
    use `to` to rename a file.

    Args:
        path_from: str, optional, source path on the local machine.
        path_to: str, optional, destination directory in the run's artifacts.

    ## YAML usage

    ```yaml
    >>> mount:
    >>>   - from: ./src
    >>>     to: /workspace/src
    >>>   - ./requirements.txt:/workspace
    >>>   - ./config.yaml
    ```

    ## Python usage

    ```python
    >>> from polyaxon._schemas.types.mounts import V1Mount
    >>> mount = [
    >>>     V1Mount(path_from="./src", path_to="/workspace/src"),
    >>>     V1Mount(path_from="./requirements.txt", path_to="/workspace"),
    >>> ]
    ```
    """

    _IDENTIFIER = "mount"

    path_from: Optional[StrictStr] = Field(alias="from", default=None)
    path_to: Optional[StrictStr] = Field(alias="to", default=None)

    def get_upload_path(self, path: str) -> Optional[PurePosixPath]:
        """Where a local path under this mount lands in its upload, relative to the
        run's folder. `None` if it isn't under it, or if `to` leaves the run's
        folder, which uploads reject.
        """
        source = PurePosixPath(self.path_from or ".")
        path = PurePosixPath(path)
        # Compared as written: both are relative to where Python starts
        if not path.is_relative_to(source):
            return None
        subpath = path.relative_to(source)
        # As the upload does, `to` is relative to the run's folder
        to = PurePosixPath(posixpath.normpath((self.path_to or "").strip("/")))
        if ".." in subpath.parts or ".." in to.parts:
            return None
        return to / subpath
