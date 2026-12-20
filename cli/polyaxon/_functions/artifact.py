import os
from typing import Union


class Artifact:
    """A file or a folder that a function returns: the run stores it, and its result
    is the path in the artifacts store."""

    def __init__(self, path: Union[str, os.PathLike]):
        self.path = os.fspath(path)

    def __repr__(self):
        return "<Artifact {}>".format(self.path)
