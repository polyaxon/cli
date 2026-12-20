import os
from typing import Dict, List, Optional, Union

from polyaxon._functions.runs import get_client


class Artifact:
    """A file or a folder that a function returns or takes.

    The run of the function that returns it stores it. A function that takes it
    starts once it's downloaded: `path` is the local copy. A remote call returns one
    that isn't: `path` is where it's stored, until `download`.
    """

    def __init__(self, path: Union[str, os.PathLike]):
        self.path = os.fspath(path)
        # The result of the run that stored it: `{"files": [path]}`, or `dirs`
        self._stored: Optional[Dict[str, List[str]]] = None

    @classmethod
    def _from_result(cls, value: Dict[str, List[str]]) -> "Artifact":
        (path,) = [*(value.get("files") or []), *(value.get("dirs") or [])]
        artifact = cls(path)
        artifact._stored = value
        return artifact

    def download(self, path_to: Optional[Union[str, os.PathLike]] = None) -> str:
        """Downloads what a remote call returned, and returns its local path, which
        `path` becomes. One that's already local isn't copied.

        Runs of a function store the same path, so it's under the run's uuid:
        `<path_to>/<run uuid>/outputs/result/model.pt`.
        """
        stored = self._stored or {}
        is_file = self.path in (stored.get("files") or [])
        if not is_file and self.path not in (stored.get("dirs") or []):
            return self.path
        run_uuid, _, path = self.path.partition("/")
        client = get_client(run_uuid=run_uuid)
        download = client.download_artifact if is_file else client.download_artifacts
        # The client's default folder has the uuid already
        path_to = os.path.join(path_to, run_uuid) if path_to else None
        self.path = download(path=path, path_to=path_to)
        return self.path

    def __repr__(self):
        return "<Artifact {}>".format(self.path)
