import os
from typing import Dict, List, Optional, Union


class Artifact:
    """A file or a folder that a function returns or takes.

    The run of the function that returns it stores it. A function that takes it
    starts once it's downloaded: `path` is the local copy.
    """

    def __init__(self, path: Union[str, os.PathLike]):
        self.path = os.fspath(path)
        # The result of the run that stored it: `{"files": [path]}`, or `dirs`
        self._stored: Optional[Dict[str, List[str]]] = None

    def __repr__(self):
        return "<Artifact {}>".format(self.path)
