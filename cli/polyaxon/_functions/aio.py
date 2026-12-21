import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, ContextManager, Optional

from polyaxon._client.run import RunClient
from polyaxon._functions.operation import Invocation, Output
from polyaxon._functions.pipeline import get_local_pipeline
from polyaxon._functions.runs import Wait


if TYPE_CHECKING:
    from polyaxon._functions.op import Op


async def _wait_for_thread(call: asyncio.Future):
    """Waits for it even if the caller is cancelled again."""
    while not call.done():
        try:
            await asyncio.wait([call])
        except asyncio.CancelledError:
            pass


async def _finish_in_thread(fn: Callable, *args) -> Any:
    """Runs a blocking call in a thread; a cancelled caller still waits for it."""
    call = asyncio.get_running_loop().run_in_executor(None, fn, *args)
    try:
        return await asyncio.shield(call)
    except asyncio.CancelledError:
        await _wait_for_thread(call)
        raise


@asynccontextmanager
async def in_threads(manager: ContextManager) -> AsyncIterator[Any]:
    """Enters and exits a blocking context manager in threads, off the event loop.
    Once entered, it's always exited, even if the caller is cancelled."""
    entering = asyncio.get_running_loop().run_in_executor(None, manager.__enter__)
    try:
        yield await asyncio.shield(entering)
    except GeneratorExit as e:
        # The caller was dropped, not cancelled: nothing can be awaited
        if entering.done() and not entering.exception():
            manager.__exit__(type(e), e, e.__traceback__)
        raise
    except BaseException as e:
        # If it was cancelled while entering, there's nothing to exit until then
        await _wait_for_thread(entering)
        if not entering.exception():
            await _finish_in_thread(manager.__exit__, type(e), e, e.__traceback__)
        raise
    else:
        await _finish_in_thread(manager.__exit__, None, None, None)


class AsyncInvocation:
    """An `Invocation` to await. Each request runs in a thread; waiting between
    them sleeps on the event loop."""

    def __init__(self, invocation: Invocation):
        self._invocation = invocation

    @property
    def uuid(self) -> str:
        return self._invocation.uuid

    @property
    def client(self) -> RunClient:
        """The run's `RunClient`: its calls block."""
        return self._invocation.client

    async def _wait(self, timeout: Optional[float]) -> Wait:
        wait = Wait(self.client, timeout)
        while True:
            interval = await asyncio.to_thread(wait.poll)
            if interval is None:
                return wait
            await asyncio.sleep(interval)

    async def status(self) -> str:
        """The run's last status."""
        return await asyncio.to_thread(self._invocation.status)

    async def wait(self, timeout: Optional[float] = None) -> str:
        """Waits for a terminal status; `WaitTimeout` leaves the run running."""
        return (await self._wait(timeout)).status

    @property
    def outputs(self) -> SimpleNamespace:
        """Its outputs, to pass one to another function with the run edge:
        `await evaluate.aio.remote(inv.outputs.model)`."""
        return self._invocation.outputs

    async def result(self, timeout: Optional[float] = None) -> Any:
        """Waits, then returns the function's value or raises its failure."""
        return await self._result(timeout)

    async def _result(self, timeout: Optional[float], name: Optional[str] = None):
        wait = await self._wait(timeout)
        return await asyncio.to_thread(
            self._invocation._read_result, wait.status, wait.conditions, name
        )

    async def cancel(self):
        """Stop the run and any unfinished children it owns."""
        await asyncio.to_thread(self._invocation.cancel)

    def __repr__(self):
        name = self._invocation._component.name
        return "<AsyncInvocation {} {}>".format(name, self.uuid)


class Aio:
    """`op.aio`: the op's remote calls, to await."""

    def __init__(self, op: "Op"):
        self._op = op

    async def submit(self, *args, **kwargs) -> AsyncInvocation:
        """Submits without waiting for the run. A cancelled caller doesn't stop it."""
        # Picked now: the call that owns it may end during the waits below
        local = get_local_pipeline()
        arguments = self._op._get_arguments(args, kwargs)
        for name, value in arguments.items():
            if isinstance(value, AsyncInvocation):
                arguments[name] = value._invocation._output_for(name)
        results = {}
        for name, value in arguments.items():
            if isinstance(value, Output):
                value = await AsyncInvocation(value._invocation)._result(
                    None, value.name
                )
                results[name] = self._op._validate(name, value)
        operation = self._op._get_operation(arguments, results)
        return AsyncInvocation(await asyncio.to_thread(operation._submit, local))

    async def remote(self, *args, **kwargs) -> Any:
        """Runs remotely and returns the value."""
        invocation = await self.submit(*args, **kwargs)
        return await invocation.result()

    def attach(self, run_uuid: str) -> AsyncInvocation:
        """The `AsyncInvocation` of a run already submitted; never resubmits."""
        return AsyncInvocation(self._op.attach(run_uuid))
