from contextlib import contextmanager
import re
from typing import Any, Dict, Iterator, List, Optional

from clipped.utils.enums import get_enum_value
from polyaxon import settings
from polyaxon._client.run import RunClient
from polyaxon._client.uploads import get_build
from polyaxon._flow.component.component import V1Component
from polyaxon._flow.matrix.mapping import V1Mapping
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._flow.run.enums import V1RunPending
from polyaxon._functions.artifact import Artifact
from polyaxon._functions.exceptions import (
    DefinitionError,
    InvocationFailed,
    InvocationSkipped,
    InvocationStopped,
    OfflineError,
    SourceError,
)
from polyaxon._functions.pipeline import (
    LocalPipeline,
    get_local_pipeline,
    get_pipeline,
)
from polyaxon._functions.runs import (
    get_client,
    get_reason,
    upload_mounts,
    wait_for_done,
)
from polyaxon._functions.types import RESULT
from polyaxon._schemas.lifecycle import LifeCycle, V1StatusCondition
from polyaxon.types import ARTIFACTS


# The operator ends a failure status with the container's termination message
# (mloperator `FormatMainContainerFailureMessage`); the worker writes it as
# `Type: message`. The leftmost match is this run's own container.
_TERMINATION = re.compile(
    r"terminated with exit code \d+(?: \([^)]*\))?: (?P<text>.+)\Z", re.DOTALL
)
# A Python identifier (dotted), then `: ` or the end: `ValueError()` writes
# `ValueError: `, which strips to `ValueError:`.
_REMOTE_TYPE = re.compile(r"(?P<type>[^\W\d][\w.]*):(?: |\Z)")
# Set while the worker imports the function's module. A process global, not a
# ContextVar: threads the import starts must see it too.
_importing_ref: Optional[str] = None


@contextmanager
def worker_import(ref: str) -> Iterator[None]:
    global _importing_ref
    _importing_ref = ref
    try:
        yield
    finally:
        _importing_ref = None


def _get_worker_text(conditions: List[V1StatusCondition]) -> Optional[str]:
    """The `Type: message` the worker left in the failure status, if any."""
    if not conditions:
        return None
    match = _TERMINATION.search(conditions[-1].message or "")
    return match.group("text").strip() if match else None


def _load_result(component: V1Component, outputs: Optional[Dict]) -> Any:
    value = (outputs or {}).get(RESULT)
    types = {io.name: io.type for io in component.outputs or []}
    if value is not None and types.get(RESULT) == ARTIFACTS:
        return Artifact._from_result(value)
    return value


def get_result(
    component: V1Component,
    run_uuid: str,
    status: str,
    conditions: List[V1StatusCondition],
    outputs: Optional[Dict],
) -> Any:
    if LifeCycle.succeeded(status):
        return _load_result(component, outputs)
    prefix = "{} (run `{}`) {}".format(component.name, run_uuid, get_enum_value(status))
    text = _get_worker_text(conditions) if LifeCycle.failed(status) else None
    if text:
        match = _REMOTE_TYPE.match(text)
        raise InvocationFailed(
            "{}: {}".format(prefix, text),
            run_uuid=run_uuid,
            status=status,
            remote_type=match.group("type") if match else None,
        )
    reason = get_reason(conditions)
    message = "{}: {}".format(prefix, reason) if reason else prefix + "."
    if LifeCycle.stopped(status):
        raise InvocationStopped(message, run_uuid=run_uuid, status=status)
    if LifeCycle.skipped(status):
        raise InvocationSkipped(message, run_uuid=run_uuid, status=status)
    raise InvocationFailed(message, run_uuid=run_uuid, status=status)


class Invocation:
    """A submitted run of a function. Waiting never resubmits it."""

    def __init__(self, client: RunClient, component: V1Component):
        self._client = client
        self._component = component

    @property
    def uuid(self) -> str:
        return self._client.run_uuid

    @property
    def client(self) -> RunClient:
        return self._client

    def status(self) -> str:
        """The run's last status."""
        status, _ = self._client.get_statuses()
        return status

    def wait(self, timeout: Optional[float] = None) -> str:
        """Waits for a terminal status; `WaitTimeout` leaves the run running."""
        status, _ = wait_for_done(self._client, timeout)
        return status

    def result(self, timeout: Optional[float] = None) -> Any:
        """Waits, then returns the function's value or raises its failure.

        `timeout=0` checks once: `WaitTimeout` if the run isn't done.
        """
        status, conditions = wait_for_done(self._client, timeout)
        return self._read_result(status, conditions)

    def _read_result(self, status: str, conditions: List[V1StatusCondition]) -> Any:
        outputs = None
        # Failures decode from the status alone; a failed refresh can't hide them.
        if LifeCycle.succeeded(status):
            self._client.refresh_data()
            outputs = self._client.run_data.outputs
        return get_result(
            component=self._component,
            run_uuid=self.uuid,
            status=status,
            conditions=conditions,
            outputs=outputs,
        )

    def cancel(self):
        """Stop the run and any unfinished children it owns."""
        self._client.stop()

    def __repr__(self):
        return "<Invocation {} {}>".format(self._component.name, self.uuid)


class Operation:
    """A component bound to params, or mapped over values. Nothing is submitted
    until it's invoked."""

    def __init__(
        self,
        component: V1Component,
        params: Optional[Dict[str, Dict[str, Any]]] = None,
        matrix: Optional[V1Mapping] = None,
    ):
        self._operation = V1Operation(
            component=component.model_copy(deep=True), params=params, matrix=matrix
        )

    @property
    def operation(self) -> V1Operation:
        return self._operation.model_copy(deep=True)

    def submit(self) -> Invocation:
        """Submit the run and return once it's accepted and its code uploaded."""
        return self._submit(get_local_pipeline())

    def _submit(self, local: Optional[LocalPipeline]) -> Invocation:
        ref = _importing_ref
        if ref:
            raise DefinitionError(
                "A remote call ran while the worker imported `{}`; put top-level "
                'calls under `if __name__ == "__main__":`.'.format(ref)
            )
        if settings.CLIENT_CONFIG.no_op or settings.CLIENT_CONFIG.is_offline:
            raise OfflineError(
                "Remote calls need the API; offline and NO_OP modes don't run anything."
            )
        client = get_client()
        content = self.operation
        if content.component.schedule:
            # A call runs once; `polyaxon run -f` starts the schedule
            content.component.schedule = None
        mounts = self._operation.component.get_resolved_mount()
        pipeline, upstream = get_pipeline(client, local)
        if mounts and not pipeline:
            if settings.CLIENT_CONFIG.is_managed:
                raise SourceError(
                    "`{}` has `mount`, but a call from a DAG, matrix or schedule op "
                    "runs standalone. Put the code in the image.".format(
                        self._operation.component.name
                    ),
                    run_uuid=None,
                )
            client.create(
                content=content,
                pending=V1RunPending.UPLOAD,
            )
            # As `polyaxon run`: with `build`, the run waits on a builder that takes
            # the upload; approving the run would start it before its image
            build = get_build(client.run_data)
            target = get_client(run_uuid=build["uuid"]) if build else client
            upload_mounts(target, mounts, self._operation.component.symlink_mode)
            target.approve()
        else:
            if mounts and self._operation.component.build:
                raise SourceError(
                    "`{}` has `build` and `mount`, but in a pipeline its mounts come "
                    "from the pipeline's upload, which doesn't reach a builder; call "
                    "it outside a pipeline, or put the code in the image.".format(
                        self._operation.component.name
                    ),
                    run_uuid=None,
                )
            # In a pipeline, its mounts pick from the pipeline's upload
            client.create(
                content=content,
                pipeline=pipeline,
                upstream=upstream,
            )
        return Invocation(client, self._operation.component)

    def remote(self, wait_timeout: Optional[float] = None) -> Any:
        """Submits the run, waits for it, and returns the function's value."""
        return self.submit().result(timeout=wait_timeout)

    def __repr__(self):
        return "<Operation {}>".format(self._operation.component.name)
