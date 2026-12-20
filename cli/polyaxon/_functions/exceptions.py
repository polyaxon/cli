from typing import Any, Dict, List, Optional

from polyaxon.exceptions import PolyaxonException


class DefinitionError(PolyaxonException):
    """An `@op` definition can't become a component."""


class ArgumentError(PolyaxonException):
    """Arguments don't bind to the function or fail its input validation."""

    def __init__(self, message: str, param: Optional[str] = None):
        super().__init__(message)
        self.param = param


class SerializationError(PolyaxonException):
    """A value can't be stored inline: it isn't JSON, or it's over the inline limit."""


class OfflineError(PolyaxonException):
    """A remote call in offline or NO_OP mode; nothing runs locally instead."""


class SourceError(PolyaxonException):
    """The function's code could not be uploaded. A pending upload fails
    the run. A local owner can catch this error and continue running."""

    def __init__(self, message: str, run_uuid: Optional[str]):
        super().__init__(message)
        self.run_uuid = run_uuid


class InvocationError(PolyaxonException):
    """A submitted run didn't produce a result."""

    def __init__(self, message: str, run_uuid: str, status: Optional[str] = None):
        super().__init__(message)
        self.run_uuid = run_uuid
        self.status = status


class WaitTimeout(InvocationError):
    """The caller stopped waiting; the run keeps going."""


class PipelineError(InvocationError):
    """The pipeline that remote calls join failed. `run_uuid` is the run it's
    about.

    - It didn't start: the remote call created no run, and later ones raise
      the same error.
    - On a laptop, it ended: the first op call failed, or the last one returned
      while the remote call was being submitted.
    - Its end couldn't be recorded: it runs until its anchor is stopped.
    """


class InvocationFailed(InvocationError):
    """The run failed. `remote_type` names the exception the function raised, as
    the run's status reports it; the traceback is in the run's logs."""

    def __init__(
        self,
        message: str,
        run_uuid: str,
        status: Optional[str] = None,
        remote_type: Optional[str] = None,
    ):
        super().__init__(message, run_uuid=run_uuid, status=status)
        self.remote_type = remote_type


class InvocationStopped(InvocationError):
    pass


class InvocationSkipped(InvocationError):
    pass


class MapError(InvocationError):
    """Some runs of a map didn't succeed; raised once all of them ended.
    `run_uuid` is the map's run.

    - `results`: each item's value, or its run's exception, in input order.
    - `errors`: the exceptions, by item index.
    - `run_uuids`: each item's run, in input order.
    """

    def __init__(
        self,
        message: str,
        run_uuid: str,
        status: Optional[str],
        results: List[Any],
        errors: Dict[int, InvocationError],
        run_uuids: List[str],
    ):
        super().__init__(message, run_uuid=run_uuid, status=status)
        self.results = results
        self.errors = errors
        self.run_uuids = run_uuids
