import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import itertools
import os
import pytest
import threading
from types import SimpleNamespace
from typing import Any, NamedTuple
from unittest import mock

from pydantic import BaseModel, ConfigDict

from polyaxon import settings
from polyaxon._client.uploads import UPLOAD_FAILED_MESSAGE
from polyaxon._constants.metadata import META_CALL_KEY, META_CONCURRENCY
from polyaxon._flow.run.enums import V1RunPending
from polyaxon._functions.operation import worker_import
from polyaxon._functions.pipeline import LocalPipeline, local_call
from polyaxon._polyaxonfile import OperationSpecification
from polyaxon._schemas.lifecycle import V1StatusCondition, V1Statuses
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import ApiException, PolyaxonClientException
from polyaxon.functions import (
    ArgumentError,
    Artifact,
    AsyncInvocation,
    DefinitionError,
    Invocation,
    InvocationError,
    InvocationFailed,
    InvocationSkipped,
    InvocationStopped,
    MapError,
    OfflineError,
    PipelineError,
    SourceError,
    WaitTimeout,
    op,
)
from polyaxon.schemas import V1CronSchedule
from tests.test_functions.utils import CODE_MOUNT, CODE_ROOT
from traceml import tracking


@op(image="img")
def add(a: int, b: int = 1, timeout: int = 10) -> int:
    return a + b


@op(image="img")
def total(values: list) -> int:
    return sum(values)


@op(image="img")
def save(path: str) -> Artifact:
    return Artifact(path)


@op(image="img")
def load(model: Artifact) -> str:
    return model.path


class Scores(NamedTuple):
    loss: float
    model: Artifact


@op(image="img")
def fit(lr: float) -> Scores:
    return Scores(lr, Artifact("model.pt"))


class ScoresModel(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    loss: float
    model: Artifact


@op(image="img")
def fit_model(lr: float) -> ScoresModel:
    return ScoresModel(loss=lr, model=Artifact("model.pt"))


@dataclass
class Checked:
    loss: float

    def __post_init__(self):
        if self.loss < 0:
            raise ValueError("negative loss")


@op(image="img")
def check(lr: float) -> Checked:
    return Checked(lr)


@op(image="img")
def driver(n: int = 1) -> int:
    for i in range(n):
        add.submit(i)
    return n


@op(image="img")
async def fetch(n: int) -> int:
    add.submit(n)
    await asyncio.sleep(0)
    if n < 0:
        raise ValueError("negative")
    return n * 2


@op(image="img")
async def hold(n: int, event: Any = None) -> int:
    add.submit(n)
    if event:
        await event.wait()
    return n * 2


@op(image="img")
async def relay(n: int, catch: bool = False) -> int:
    try:
        return await add.aio.remote(n)
    except asyncio.CancelledError:
        if catch:
            return 0
        raise


async def _until(condition):
    # A local call's run starts and ends in threads
    async def poll():
        while not condition():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(poll(), 10)


@op(image="img", queue="agent/cpu")
def outer(n: int) -> int:
    add.submit(0)
    # A nested call and threads join the call
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(add.submit, range(n)))
    return driver(1) + n


def _failure(text=None, exit_code=1, reason="Error"):
    # The operator's failure message; the worker's termination message ends it.
    message = (
        "Job has reached the specified backoff limit after 1 failed attempt(s). "
        'Main container "polyaxon-main" in pod "plx-1" terminated with exit code '
        "{} ({})".format(exit_code, reason)
    )
    if text:
        message = "{}: {}".format(message, text)
    return [_condition(V1Statuses.FAILED, "BackoffLimitExceeded", message)]


def _condition(status, reason=None, message=None):
    return V1StatusCondition.get_condition(
        type=status, status="True", reason=reason, message=message
    )


def _client_error(status):
    error = PolyaxonClientException("Api error")
    error.__cause__ = ApiException(status=status)
    return error


@pytest.mark.functions_mark
class TestRemote(BaseTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("polyaxon._functions.runs.RunClient")
        self.client_cls = patcher.start()
        self.addCleanup(patcher.stop)
        self.client = self.client_cls.return_value
        self.client.run_uuid = "uuid1"
        self.client.run_data = SimpleNamespace(outputs=None)
        sleep = mock.patch("polyaxon._functions.runs.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)
        # Each test looks the pod's pipeline up again
        for name, value in [
            ("_pod_pipeline", None),
            ("_local_pipeline", None),
        ]:
            patcher = mock.patch("polyaxon._functions.pipeline." + name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(tracking, "TRACKING_RUN", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run = mock.MagicMock()
        patcher = mock.patch.object(tracking, "init", side_effect=self._init)
        self.init = patcher.start()
        self.addCleanup(patcher.stop)

    def _init(self, **kwargs):
        # As `tracking.init` does: its run becomes `tracking`'s
        tracking.TRACKING_RUN = self.run
        return self.run

    def _finish(self, status, outputs=None, conditions=None):
        self.client.get_statuses.side_effect = [
            (V1Statuses.RUNNING, []),
            (status, conditions or [_condition(status)]),
        ]
        self.client.run_data = SimpleNamespace(outputs=outputs)

    def test_success(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        assert add.remote(1, b=2) == 3
        self.client_cls.assert_called_once_with(run_uuid=None)
        kwargs = self.client.create.call_args.kwargs
        assert kwargs["content"].params["a"].value == 1
        assert kwargs["content"].params["b"].value == 2
        assert kwargs["content"].params["a"].verbatim is True
        assert kwargs.get("meta_info") is None
        self.client.refresh_data.assert_called_once_with()

    def test_remote_is_bind_then_remote(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        add.remote(1, timeout=30)
        via_op = self.client.create.call_args.kwargs["content"].to_dict()
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        add.bind(1, timeout=30).remote()
        via_bind = self.client.create.call_args.kwargs["content"].to_dict()
        assert via_op == via_bind
        assert via_op["params"]["timeout"] == {"value": 30, "verbatim": True}

    def test_submit_returns_without_waiting(self):
        invocation = add.submit(1, b=2)
        assert isinstance(invocation, Invocation)
        assert invocation.uuid == "uuid1"
        assert invocation.client is self.client
        self.client.create.assert_called_once()
        self.client.get_statuses.assert_not_called()

    def test_invocation_status_and_wait(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        invocation = add.submit(1)
        assert invocation.status() == V1Statuses.RUNNING
        assert invocation.wait() == V1Statuses.SUCCEEDED
        # Waiting reads no outputs
        self.client.refresh_data.assert_not_called()

    def test_result_with_zero_timeout_checks_once(self):
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        invocation = add.submit(1)
        with pytest.raises(WaitTimeout):
            invocation.result(timeout=0)
        self.client.get_statuses.assert_called_once_with()
        self.sleep.assert_not_called()

    def test_cancel_stops_the_run(self):
        add.submit(1).cancel()
        self.client.stop.assert_called_once_with()

    def test_attach_never_submits(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        invocation = add.attach("uuid1")
        assert invocation.result() == 3
        self.client_cls.assert_called_once_with(run_uuid="uuid1")
        self.client.create.assert_not_called()

    def test_none_result(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": None})
        assert add.remote(1) is None

    def test_artifact_results(self):
        stored = {"files": ["uuid0/outputs/result/model.pt"]}
        self._map_runs((V1Statuses.SUCCEEDED, {"result": stored}))
        for call in (
            lambda: save.remote("model.pt"),
            lambda: save.attach("uuid1").result(),
            lambda: self._run_aio(save.aio.remote("model.pt")),
            lambda: save.map(["model.pt"])[0],
        ):
            self._finish(V1Statuses.SUCCEEDED, {"result": stored})
            artifact = call()
            assert isinstance(artifact, Artifact)
            # Where it's stored: nothing is downloaded
            assert artifact.path == "uuid0/outputs/result/model.pt"
            assert load.bind(artifact).operation.params["model"].value == stored
        self.client.download_artifact.assert_not_called()
        # Not declared as one, or no value
        self._finish(V1Statuses.SUCCEEDED, {"result": stored})
        assert add.remote(1) == stored
        self._finish(V1Statuses.SUCCEEDED, {"result": None})
        assert save.remote("model.pt") is None

    def test_named_outputs_come_back_as_the_returned_class(self):
        # The outputs also hold each metric's last value
        stored = {"files": ["uuid0/outputs/model/model.pt"]}
        outputs = {"loss": 0.5, "model": stored, "accuracy": 0.9}
        self._map_runs((V1Statuses.SUCCEEDED, outputs))
        for function, result_class in [(fit, Scores), (fit_model, ScoresModel)]:
            for call in (
                lambda f: f.remote(0.1),
                lambda f: f.attach("uuid1").result(),
                lambda f: self._run_aio(f.aio.remote(0.1)),
                lambda f: self._run_aio(f.aio.attach("uuid1").result()),
                lambda f: f.map([0.1])[0],
            ):
                self._finish(V1Statuses.SUCCEEDED, outputs)
                scores = call(function)
                assert isinstance(scores, result_class)
                assert scores.loss == 0.5
                assert scores.model.path == "uuid0/outputs/model/model.pt"

    def test_outputs_that_dont_build_the_class_raise_an_invocation_error(self):
        self._finish(V1Statuses.SUCCEEDED, {"loss": -1.0})
        with pytest.raises(InvocationError, match="reading its outputs failed") as e:
            check.remote(0.1)
        assert e.value.run_uuid == "uuid1"
        # Its type only: the class's message can hold a value
        assert "negative" not in str(e.value)
        # The map's other values still come back
        self._finish(V1Statuses.SUCCEEDED)
        self._map_runs(
            (V1Statuses.SUCCEEDED, {"loss": 1.0}),
            (V1Statuses.SUCCEEDED, {"loss": -1.0}),
        )
        first, second = check.map([0.1, 0.2], return_exceptions=True)
        assert first == Checked(1.0)
        assert isinstance(second, InvocationError)

    def test_an_output_passes_with_its_run_edge(self):
        upstream = mock.MagicMock(run_uuid="upstream1")
        upstream.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
        # A metric took `model`'s name: `loss` is still read alone
        upstream.run_data = SimpleNamespace(outputs={"loss": 2, "model": 0.9})
        invocation = Invocation(upstream, fit.component, Scores)
        for submit, outputs in [
            (add.submit, invocation.outputs),
            (
                lambda *args, **kwargs: asyncio.run(add.aio.submit(*args, **kwargs)),
                AsyncInvocation(invocation).outputs,
            ),
        ]:
            submit(1, b=outputs.loss)
            params = self.client.create.call_args.kwargs["content"].params
            assert params["b"].to_dict() == {
                "ref": "runs.upstream1",
                "value": "outputs.loss",
                "verbatim": True,
            }
        # The invocation itself: the caller picks the output
        upstream.reset_mock()
        for call in (
            lambda: add.submit(1, b=invocation),
            lambda: asyncio.run(add.aio.submit(1, b=invocation)),
            lambda: asyncio.run(add.aio.submit(1, b=AsyncInvocation(invocation))),
        ):
            with pytest.raises(ArgumentError, match="inv.outputs.loss") as e:
                call()
            assert e.value.param == "b"
        with pytest.raises(ArgumentError, match="`map` takes values"):
            add.map([invocation.outputs.loss])
        upstream.get_statuses.assert_not_called()

    def test_artifact_download(self):
        for key, name in [
            ("files", "download_artifact"),
            ("dirs", "download_artifacts"),
        ]:
            for path_to, expected in [("models", "models/uuid0"), (None, None)]:
                # A cache hit returns the path in the original run
                stored = {key: ["uuid0/outputs/result/model"]}
                self._finish(V1Statuses.SUCCEEDED, {"result": stored})
                artifact = save.remote("model")
                download = getattr(self.client, name)
                download.reset_mock()
                download.return_value = "/local/model"
                self.client_cls.reset_mock()
                assert artifact.download(path_to) == "/local/model"
                self.client_cls.assert_called_once_with(run_uuid="uuid0")
                download.assert_called_once_with(
                    path="outputs/result/model", path_to=expected
                )
                assert artifact.path == "/local/model"
                # It's local now, and still stored
                assert artifact.download() == "/local/model"
                download.assert_called_once()
                assert load.bind(artifact).operation.params["model"].value == stored

    def test_download_of_a_whole_run_folder(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": {"dirs": ["uuid0"]}})
        save.remote("model").download("models")
        self.client_cls.assert_called_with(run_uuid="uuid0")
        self.client.download_artifacts.assert_called_once_with(
            path="", path_to="models/uuid0"
        )

    def test_a_local_artifact_isnt_downloaded(self):
        assert save("model.pt").download("models") == "model.pt"
        self.client.download_artifact.assert_not_called()

    def _failed(self, conditions):
        self._finish(V1Statuses.FAILED, {"result": None}, conditions)
        with pytest.raises(InvocationFailed) as e:
            add.remote(1)
        assert e.value.run_uuid == "uuid1"
        assert e.value.status == V1Statuses.FAILED
        return e.value

    def test_failed_reads_the_worker_error_from_the_status(self):
        error = self._failed(_failure("ValueError: bad\nsecond line"))
        assert str(error) == "add (run `uuid1`) failed: ValueError: bad\nsecond line"
        assert error.remote_type == "ValueError"

    def test_nested_failure_reads_as_a_chain(self):
        # A parent's worker text is its child's InvocationFailed message.
        child = "boom (run `c1`) failed: ValueError: child failed"
        error = self._failed(_failure("InvocationFailed: " + child))
        assert str(error) == "add (run `uuid1`) failed: InvocationFailed: " + child
        assert error.remote_type == "InvocationFailed"

    def test_typed_errors_without_message_or_ascii_names(self):
        # `ValueError()` writes `ValueError: `, stripped to `ValueError:`.
        error = self._failed(_failure("ValueError: "))
        assert error.remote_type == "ValueError"
        error = self._failed(_failure("Échec: raté"))
        assert error.remote_type == "Échec"

    def test_failed_status_skips_the_outputs_refresh(self):
        # A refresh error after a failure must not replace InvocationFailed.
        self.client.refresh_data.side_effect = _client_error(503)
        error = self._failed(_failure("ValueError: bad"))
        assert error.remote_type == "ValueError"
        self.client.refresh_data.assert_not_called()

    def test_failed_without_worker_error(self):
        # Killed before the worker could write (OOM, platform timeout).
        error = self._failed(_failure(exit_code=137, reason="OOMKilled"))
        assert str(error).startswith("add (run `uuid1`) failed: BackoffLimitExceeded")
        assert "exit code 137 (OOMKilled)" in str(error)
        assert error.remote_type is None

        error = self._failed(_failure("no type here"))
        assert str(error) == "add (run `uuid1`) failed: no type here"
        assert error.remote_type is None

    def test_terminal_statuses(self):
        for status, error_cls in [
            (V1Statuses.FAILED, InvocationFailed),
            (V1Statuses.UPSTREAM_FAILED, InvocationFailed),
            (V1Statuses.STOPPED, InvocationStopped),
            (V1Statuses.SKIPPED, InvocationSkipped),
        ]:
            self._finish(status)
            with pytest.raises(error_cls) as e:
                add.remote(1)
            assert e.value.status == status
            assert e.value.run_uuid == "uuid1"

    def test_wait_raises_api_errors(self):
        # The client already retried what it can
        for status in (404, 429, 503):
            self.client.get_statuses.reset_mock()
            self.client.get_statuses.side_effect = [
                (V1Statuses.RUNNING, []),
                _client_error(status),
            ]
            with pytest.raises(PolyaxonClientException):
                add.attach("uuid1").wait()
            assert self.client.get_statuses.call_count == 2
        self.client.create.assert_not_called()

    def test_wait_timeout_never_sleeps_past_the_deadline(self):
        clock = [0.0]
        self.sleep.side_effect = lambda seconds: clock.__setitem__(
            0, clock[0] + seconds
        )
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        with (
            mock.patch("polyaxon._functions.runs.time.monotonic", lambda: clock[0]),
            mock.patch.object(settings.CLIENT_CONFIG, "watch_interval", 4),
        ):
            with pytest.raises(WaitTimeout) as e:
                add.bind(1).remote(wait_timeout=10)
        assert [c.args[0] for c in self.sleep.call_args_list] == [4, 4, 2]
        assert e.value.run_uuid == "uuid1"
        assert e.value.status == V1Statuses.RUNNING
        self.client.refresh_data.assert_not_called()

    def test_zero_wait_polls_once(self):
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        with pytest.raises(WaitTimeout):
            add.bind(1).remote(wait_timeout=0)
        assert self.client.get_statuses.call_count == 1
        self.sleep.assert_not_called()

    def test_wait_timeout_limits_the_client_retries(self):
        self.client.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
        invocation = add.attach("uuid1")
        with (
            mock.patch("polyaxon._functions.runs.time.monotonic", return_value=100),
            mock.patch("polyaxon._functions.runs.retry_deadline") as deadline,
        ):
            invocation.wait(timeout=10)
            invocation.wait()
        assert deadline.call_args_list == [mock.call(110), mock.call(None)]

    def test_offline_and_no_op(self):
        for key in ("is_offline", "no_op"):
            with mock.patch.object(settings.CLIENT_CONFIG, key, True):
                with pytest.raises(OfflineError):
                    add.remote(1)
        self.client_cls.assert_not_called()

    def _map_runs(self, *runs):
        # The map's runs, as the list returns them: `(status, outputs)` each
        results = [
            SimpleNamespace(uuid="t{}".format(i), status=status, outputs=outputs)
            for i, (status, outputs) in enumerate(runs)
        ]
        self.client.list_children.return_value = SimpleNamespace(
            results=results, count=len(results)
        )

    def test_map_submits_one_mapping_and_returns_values_in_order(self):
        self._finish(V1Statuses.SUCCEEDED)
        self._map_runs(
            (V1Statuses.SUCCEEDED, {"result": 2}),
            (V1Statuses.SUCCEEDED, {"result": 4}),
        )
        assert add.map([1, 3], [1, 1], concurrency=2) == [2, 4]
        content = self.client.create.call_args.kwargs["content"]
        assert content.params is None
        assert content.matrix.to_dict() == {
            "kind": "mapping",
            "concurrency": 2,
            "verbatim": True,
            "values": [
                {"a": 1, "b": 1, "timeout": 10},
                {"a": 3, "b": 1, "timeout": 10},
            ],
        }
        self.client.list_children.assert_called_once_with(
            query="created_at:_any_", sort="created_at", limit=100, offset=0
        )
        # Succeeded runs' values come with the list
        assert self.client.get_statuses.call_count == 2

    def test_calls_ignore_the_schedule(self):
        schedule = V1CronSchedule(cron="0 0 * * *")
        nightly = op(add.fn, image="img", schedule=schedule)
        bound = nightly.bind(1)
        bound.submit()
        self._finish(V1Statuses.SUCCEEDED, {"result": 2})
        assert nightly.remote(1) == 2
        self._finish(V1Statuses.SUCCEEDED)
        self._map_runs((V1Statuses.SUCCEEDED, {"result": 2}))
        assert nightly.map([1]) == [2]

        assert self.client.create.call_count == 3
        for call in self.client.create.call_args_list:
            compiled = OperationSpecification.compile_operation(call.kwargs["content"])
            assert compiled.schedule is None
        # The bound call keeps it, for `polyaxon run -f file.py:name`
        assert bound.operation.component.schedule == schedule

    def test_map_passes_a_single_iterables_items_whole(self):
        self._finish(V1Statuses.SUCCEEDED)
        self._map_runs(
            (V1Statuses.SUCCEEDED, {"result": 3}),
            (V1Statuses.SUCCEEDED, {"result": 3}),
        )
        assert total.map([[1, 2], (3,)]) == [3, 3]
        matrix = self.client.create.call_args.kwargs["content"].matrix
        assert matrix.values == [{"values": [1, 2]}, {"values": [3]}]
        assert matrix.concurrency == 8

    def test_map_sends_each_item_as_it_was_given(self):
        def rows():
            row = [[0]]
            for value in (1, 2):
                # The same object, changed for the next item
                row[0][0] = value
                yield row

        self._finish(V1Statuses.SUCCEEDED)
        self._map_runs(
            (V1Statuses.SUCCEEDED, {"result": 1}),
            (V1Statuses.SUCCEEDED, {"result": 2}),
        )
        assert total.map(rows()) == [1, 2]
        matrix = self.client.create.call_args.kwargs["content"].matrix
        assert matrix.values == [{"values": [[1]]}, {"values": [[2]]}]

    def test_map_rejects_arguments_before_submitting(self):
        for args, kwargs in [
            ((), {}),
            ((1,), {}),
            (([1, 2], [1]), {}),
            # An endless iterable stops at the first item the other lacks
            (([1, 2], itertools.count()), {}),
            ((["x"],), {}),
            (([add.attach("uuid0")],), {}),
            (([add.aio.attach("uuid0")],), {}),
            (([1],), {"concurrency": 0}),
            (([1],), {"concurrency": True}),
        ]:
            with pytest.raises(ArgumentError):
                add.map(*args, **kwargs)
        self.client.create.assert_not_called()

    def test_map_of_nothing_submits_nothing(self):
        assert add.map([]) == []
        assert add.map([], []) == []
        self.client_cls.assert_not_called()

    def test_map_lists_all_its_runs(self):
        self._finish(V1Statuses.SUCCEEDED)
        runs = [
            SimpleNamespace(uuid=v, status=V1Statuses.SUCCEEDED, outputs={"result": v})
            for v in (1, 2, 3)
        ]
        self.client.list_children.side_effect = [
            SimpleNamespace(results=runs[:2], count=3),
            SimpleNamespace(results=runs[2:], count=3),
        ]
        assert add.map([1, 2, 3]) == [1, 2, 3]
        offsets = [c.kwargs["offset"] for c in self.client.list_children.call_args_list]
        assert offsets == [0, 2]

    def test_a_failed_run_raises_map_error_once_all_ended(self):
        self._map_runs(
            (V1Statuses.SUCCEEDED, {"result": 2}),
            (V1Statuses.FAILED, None),
            (V1Statuses.STOPPED, None),
        )
        for return_exceptions in (False, True):
            self.client.get_statuses.side_effect = [
                (V1Statuses.RUNNING, []),
                (V1Statuses.FAILED, [_condition(V1Statuses.FAILED)]),
                # The list leaves out how each run ended
                (V1Statuses.FAILED, _failure("ValueError: bad")),
                (V1Statuses.STOPPED, [_condition(V1Statuses.STOPPED)]),
            ]
            if return_exceptions:
                results = add.map([1, 2, 3], return_exceptions=True)
            else:
                with pytest.raises(MapError) as e:
                    add.map([1, 2, 3])
                assert e.value.run_uuid == "uuid1"
                assert e.value.status == V1Statuses.FAILED
                assert e.value.run_uuids == ["t0", "t1", "t2"]
                assert e.value.errors == {1: e.value.results[1], 2: e.value.results[2]}
                assert "2 of 3 runs didn't succeed; item 1" in str(e.value)
                results = e.value.results
            assert results[0] == 2
            assert isinstance(results[1], InvocationFailed)
            assert results[1].run_uuid == "t1"
            assert results[1].remote_type == "ValueError"
            assert isinstance(results[2], InvocationStopped)
            self.client_cls.assert_any_call(run_uuid="t1")

    def test_map_names_its_run_when_reading_its_runs_fails(self):
        self._map_runs((V1Statuses.SUCCEEDED, {"result": 2}), (V1Statuses.FAILED, None))
        page = self.client.list_children.return_value
        for listing, ending in [
            (ApiException(status=403), []),
            ([page], [_client_error(404)]),
        ]:
            self.client.list_children.side_effect = listing
            self.client.get_statuses.side_effect = [(V1Statuses.FAILED, []), *ending]
            with pytest.raises(InvocationError, match="run `uuid1`.*ended") as e:
                add.map([1, 2], return_exceptions=True)
            assert e.value.run_uuid == "uuid1"
            assert e.value.status == V1Statuses.FAILED

    def test_a_map_that_made_no_runs_raises_its_own_end(self):
        self._map_runs()
        self._finish(V1Statuses.FAILED, conditions=_failure())
        with pytest.raises(InvocationFailed) as e:
            add.map([1])
        assert e.value.run_uuid == "uuid1"
        # Runs went missing
        self._finish(V1Statuses.SUCCEEDED)
        with pytest.raises(InvocationError, match="made 0 runs for 1 items"):
            add.map([1])

    def test_a_pods_map_joins_its_run(self):
        self._in_pod()
        self._map_runs((V1Statuses.SUCCEEDED, {"result": 3}))
        assert add.map([1]) == [3]
        assert self._pipelines() == ["parent1"]
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"

    def test_children_go_to_the_pods_project(self):
        self._in_pod()
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        assert add.remote(1) == 3
        self.client_cls.assert_called_once_with(
            owner="acme", project="testing", run_uuid=None
        )

    def _in_pod(self):
        patchers = [mock.patch.object(settings.CLIENT_CONFIG, "is_managed", True)]
        # Its client and its pipeline read the pod's run
        for module in ("runs", "pipeline"):
            patchers.append(
                mock.patch(
                    "polyaxon._functions.{}.get_run_info".format(module),
                    return_value=("acme", "testing", "parent1"),
                )
            )
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
        self.client.run_data = SimpleNamespace(outputs={"result": 3})
        get_run = self.client.client.runs_v1.get_run
        get_run.return_value = SimpleNamespace(kind="job", pipeline=None)
        self._map_runs()  # No earlier calls
        return get_run

    def _pipelines(self):
        return [c.kwargs["pipeline"] for c in self.client.create.call_args_list]

    def _previous(self, uuid, status, index=-1, pending=None, original=None):
        meta = self.client.create.call_args_list[index].kwargs["meta_info"]
        assert meta[META_CALL_KEY]
        run = SimpleNamespace(
            uuid=uuid, status=status, meta_info=meta, pending=pending, original=original
        )
        client = mock.MagicMock(run_uuid=uuid, run_data=run)
        client.get_statuses.return_value = (status, [])
        return client

    def _replay(self, *calls, runtime="job"):
        # A fresh pod for the same caller, now a DAG with the first pod's calls.
        self.client.client.runs_v1.get_run.return_value = SimpleNamespace(
            kind="dag", runtime=runtime, pipeline=None
        )
        self.caller = mock.MagicMock()
        self.caller.list_children.return_value = SimpleNamespace(
            results=[call.run_data for call in calls], count=len(calls)
        )
        clients = {"parent1": self.caller, **{call.run_uuid: call for call in calls}}
        self.client_cls.side_effect = lambda run_uuid, **kw: (
            self.client if run_uuid is None else clients[run_uuid]
        )
        self.client.create.reset_mock()
        return mock.patch("polyaxon._functions.pipeline._pod_pipeline", None)

    def test_replay_matches_arguments_and_numbers_only_identical_calls(self):
        self._in_pod()
        for n in (1, 2, 1):
            add.submit(n)
        first = self._previous("first", V1Statuses.SUCCEEDED, 0)
        first.run_data.outputs = {"result": 2}
        second = self._previous("second", V1Statuses.RUNNING, 1)
        third = self._previous("third", V1Statuses.QUEUED, 2)
        with self._replay(first, second, third):
            assert add.submit(2).uuid == "second"
            assert add.remote(a=1, b=1) == 2
            assert asyncio.run(add.aio.submit(1)).uuid == "third"
            self.client.create.assert_not_called()
            add.submit(1)
            add.submit(3)
            assert self._pipelines() == ["parent1", "parent1"]
        for call in (first, second, third):
            call.resume.assert_not_called()
        self.caller.list_children.assert_called_once_with(
            query="created_at:_any_,upstream:parent1",
            sort="created_at",
            limit=100,
            offset=0,
        )

    def test_replay_runs_a_services_calls_again(self):
        # A notebook's kernel restarts: its next calls aren't the earlier ones
        self._in_pod()
        add.submit(1)
        old = self._previous("old", V1Statuses.SUCCEEDED)
        with self._replay(old, runtime="service"):
            add.submit(1)
        self.client.create.assert_called_once()
        self.caller.list_children.assert_not_called()

    def test_replay_matches_an_output_by_its_run(self):
        self._in_pod()
        first, second = [mock.MagicMock(run_uuid=uuid) for uuid in ("up1", "up2")]
        for upstream in (first, second):
            upstream.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
            upstream.run_data = SimpleNamespace(outputs={"result": 7})
        add.submit(Invocation(first, add.component))
        previous = self._previous("old", V1Statuses.SUCCEEDED)
        with self._replay(previous):
            assert add.submit(Invocation(first, add.component)).uuid == "old"
            self.client.create.assert_not_called()
            add.submit(Invocation(second, add.component))
        self.client.create.assert_called_once()

    def test_replay_runs_a_call_with_new_settings_again(self):
        self._in_pod()
        add.submit(1)
        previous = self._previous("old", V1Statuses.SUCCEEDED)
        with self._replay(previous):
            op(add.fn, image="new").submit(1)
        self.client.create.assert_called_once()

    def test_replay_waits_for_a_stopping_call_before_deciding(self):
        self._in_pod()
        add.submit(1)
        old = self._previous("old", V1Statuses.RUNNING)
        old.get_artifacts_tree.return_value = SimpleNamespace(files={}, dirs=["out"])

        def refresh():
            old.run_data.status = next(statuses)

        old.refresh_data.side_effect = refresh
        for final in (V1Statuses.SUCCEEDED, V1Statuses.STOPPED):
            old.reset_mock()
            old.run_data.status = V1Statuses.RUNNING
            old.get_statuses.return_value = (final, [])
            # It started stopping after the caller listed its runs.
            statuses = iter([V1Statuses.STOPPING, final])
            with self._replay(old):
                assert add.submit(1).uuid == "old"
            old.get_statuses.assert_called_once()
            assert old.resume.called == (final == V1Statuses.STOPPED)
            self.client.create.assert_not_called()

    def test_replay_resumes_the_replacement_with_its_checkpoint(self):
        self._in_pod()
        add.submit(1)
        old = self._previous("old", V1Statuses.STOPPED)
        old.get_artifacts_tree.return_value = SimpleNamespace(files={}, dirs=[])
        with self._replay(old):
            add.submit(1)
        old.resume.assert_not_called()
        new = self._previous("new", V1Statuses.FAILED)
        new.get_artifacts_tree.return_value = SimpleNamespace(files={"x": 1}, dirs=[])
        with self._replay(old, new):
            self.caller.list_children.side_effect = [
                SimpleNamespace(results=[old.run_data], count=2),
                SimpleNamespace(results=[new.run_data], count=2),
            ]
            assert add.submit(1).uuid == "new"
        assert self.caller.list_children.call_args.kwargs["offset"] == 1
        new.resume.assert_called_once_with()
        self.client.create.assert_not_called()

    @mock.patch("polyaxon._functions.runs.logger.warning")
    def test_replay_logs_storage_errors_but_raises_request_errors(self, warn):
        self._in_pod()
        add.submit(1)
        old = self._previous("old", V1Statuses.FAILED)
        old.get_artifacts_tree.side_effect = [
            _client_error(503),
            SimpleNamespace(files={}, dirs=[], error="Access denied"),
        ]
        with self._replay(old), pytest.raises(PolyaxonClientException):
            add.submit(1)
        self.client.create.assert_not_called()
        with self._replay(old):
            add.submit(1)
        self.client.create.assert_called_once()
        assert "Access denied" in str(warn.call_args)
        old.resume.assert_not_called()

    def test_replay_replaces_stopped_builds_and_failed_cache_hits(self):
        self._in_pod()
        self._map_runs((V1Statuses.SUCCEEDED, {"result": 2}))
        add.map([1])
        add.submit(2)
        build = self._previous(
            "build", V1Statuses.STOPPED, 0, pending=V1RunPending.BUILD
        )
        hit = self._previous("hit", V1Statuses.FAILED, 1, original={"uuid": "source"})
        with self._replay(build, hit):
            assert add.map([1]) == [2]
            add.submit(2)
        assert self.client.create.call_count == 2
        for call in (build, hit):
            call.get_artifacts_tree.assert_not_called()
            call.resume.assert_not_called()

    def test_replay_resumes_a_successful_map_with_a_stopped_item(self):
        self._in_pod()
        self._map_runs((V1Statuses.SUCCEEDED, {"result": 2}))
        add.map([1])
        old = self._previous("map", V1Statuses.SUCCEEDED)
        old.list_children.side_effect = [
            SimpleNamespace(results=[SimpleNamespace(status=V1Statuses.STOPPED)]),
            self.client.list_children.return_value,
        ]
        with self._replay(old):
            assert add.map([1]) == [2]
        old.resume.assert_called_once_with()
        old.get_artifacts_tree.assert_not_called()
        self.client.create.assert_not_called()
        assert old.list_children.call_args_list[0].kwargs["query"] == (
            "created_at:_any_,status:stopped"
        )

    def test_a_pods_children_join_its_run(self):
        get_run = self._in_pod()
        assert add.remote(1) == 3
        assert add.remote(2) == 3
        # The server makes the pod's run their pipeline: no other run
        get_run.assert_called_once_with("acme", "testing", "parent1")
        self.client.list_children.assert_not_called()
        assert self._pipelines() == ["parent1", "parent1"]
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"
        assert self.client_cls.call_count == 2

    def test_a_childs_calls_join_its_pipeline(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            # A calling job
            SimpleNamespace(runtime="job", meta_info=None),
        ]
        assert add.remote(1) == 3
        get_run.assert_called_with("acme", "testing", "pipeline1")
        # Its own earlier calls, in the pipeline of the run that called it
        assert [c.kwargs["run_uuid"] for c in self.client_cls.call_args_list] == [
            None,
            "pipeline1",
        ]
        query = self.client.list_children.call_args.kwargs["query"]
        assert query == "created_at:_any_,upstream:parent1"
        assert self._pipelines() == ["pipeline1"]
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"

    def test_dag_op_children_stay_standalone(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="dag1", kind="dag")),
            SimpleNamespace(runtime="dag", meta_info=None),
        ]
        assert add.remote(1) == 3
        assert add.remote(2) == 3
        assert get_run.call_count == 2
        assert self._pipelines() == [None, None]
        assert self.client.create.call_args.kwargs["upstream"] is None

    def test_matrix_op_children_stay_standalone(self):
        # Only a DAG is a manual pipeline, whatever its `meta_info` holds
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(
            pipeline=SimpleNamespace(uuid="matrix1", kind="matrix")
        )
        assert add.remote(1) == 3
        get_run.assert_called_once_with("acme", "testing", "parent1")
        assert self._pipelines() == [None]

    def test_mounted_children_of_a_matrix_op_raise(self):
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(
            pipeline=SimpleNamespace(uuid="matrix1", kind="matrix")
        )
        mounted = op(add.fn, image="img", mount=[CODE_MOUNT])
        with pytest.raises(SourceError, match="runs standalone") as e:
            mounted.remote(1)
        assert e.value.run_uuid is None
        self.client.create.assert_not_called()

    def test_a_built_mounted_child_in_a_pipeline_raises(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            SimpleNamespace(runtime="job", meta_info=None),
        ]
        build = {"hubRef": "kaniko", "connection": "registry"}
        built = op(add.fn, image="img", mount=[CODE_MOUNT], build=build)
        # Its mounts would come from the pipeline's upload, never a builder's
        with pytest.raises(SourceError, match="doesn't reach a builder") as e:
            built.remote(1)
        assert e.value.run_uuid is None
        self.client.create.assert_not_called()

    def test_threads_share_one_pipeline(self):
        get_run = self._in_pod()
        # One client for all: the pipeline reads it running
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(add.submit, range(4)))
        get_run.assert_called_once()
        assert self._pipelines() == ["parent1"] * 4

    def test_lookup_errors_are_not_cached(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            ApiException(status=503),
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            SimpleNamespace(runtime="job", meta_info=None),
        ]
        with pytest.raises(ApiException):
            add.remote(1)
        self.client.create.assert_not_called()
        assert add.remote(1) == 3
        assert self._pipelines() == ["pipeline1"]

    def test_laptop_calls_send_no_pipeline(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})
        assert add.remote(1) == 3
        assert self._pipelines() == [None]
        self.client.client.runs_v1.get_run.assert_not_called()

    def test_local_calls_in_a_pod_join_the_pods_pipeline(self):
        self._in_pod()
        assert driver(1) == 1
        # The pod's run owns it: the call isn't a run
        assert self._pipelines() == ["parent1"]
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"

    def _on_laptop(self, uploader=None):
        """A local call's clients: its anchor's, its first child's (and the
        uploader's), then its other children's."""
        anchor = mock.MagicMock(owner="acme", project="test", run_uuid="anchor1")
        first = [anchor, self.client] + ([uploader] if uploader else [])
        self.client_cls.side_effect = itertools.chain(
            first, itertools.repeat(self.client)
        )
        return anchor

    @staticmethod
    def _anchor_spec(anchor):
        kwargs = anchor.create.call_args.kwargs
        assert kwargs["is_managed"] is False
        return kwargs["content"].component

    @staticmethod
    def _statuses(client):
        return [c.args[0] for c in client.log_status.call_args_list]

    def test_a_local_call_without_remote_calls_is_a_run(self):
        anchor = self._on_laptop()
        assert driver(0) == 0
        anchor.create.assert_called_once()
        # A job with no container: the call runs here, its arguments are logged
        assert self._anchor_spec(anchor).to_dict() == {
            "name": "driver",
            "run": {"kind": "job"},
        }
        assert anchor.create.call_args.kwargs["meta_info"] is None
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        self.client.create.assert_not_called()

    def test_the_anchor_takes_only_its_childrens_queue_and_code(self):
        anchor = self._on_laptop()
        gated = self._relative_mount(
            queue="agent/cpu",
            is_approved=False,
            hooks=[{"hubRef": "slack", "trigger": "succeeded"}],
            tags=["nightly"],
        )
        assert gated(1) == 2
        # No approval to wait for and no hook to fire for a call that runs here
        assert self._anchor_spec(anchor).to_dict() == {
            "name": "add",
            "queue": "agent/cpu",
            "mount": [".:code"],
            "run": {"kind": "job"},
        }

    def test_the_anchor_carries_the_concurrency(self):
        anchor = self._on_laptop()
        fan = op(driver.fn, image="img", concurrency=2)
        assert fan(0) == 0
        # Its children's limit once the server promotes it
        assert anchor.create.call_args.kwargs["meta_info"] == {META_CONCURRENCY: 2}

    def test_a_local_call_logs_its_inputs_and_result(self):
        self._on_laptop()
        assert add(2, b=3) == 5
        # With the defaults, as `bind` stores them
        self.run.log_inputs.assert_called_once_with(
            async_req=False, a=2, b=3, timeout=10
        )
        self.run.log_outputs.assert_called_once_with(async_req=False, result=5)

    def test_a_local_call_logs_each_named_output(self):
        self._on_laptop()
        assert fit(0.5).loss == 0.5
        # The artifact is the caller's file: not logged
        self.run.log_outputs.assert_called_once_with(async_req=False, loss=0.5)

    def test_an_async_call_is_a_run_until_it_returns(self):
        anchor = self._on_laptop()

        async def main():
            event = asyncio.Event()
            call = hold(2, event)
            anchor.create.assert_not_called()
            task = asyncio.ensure_future(call)
            await _until(self._pipelines)
            assert self._statuses(anchor) == [V1Statuses.RUNNING]
            self.run.log_outputs.assert_not_called()
            event.set()
            return await task

        assert asyncio.run(main()) == 4
        assert self._pipelines() == ["anchor1"]
        self.run.log_inputs.assert_called_once_with(async_req=False, n=2)
        self.run.log_outputs.assert_called_once_with(async_req=False, result=4)
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]

    def test_an_async_call_that_doesnt_return(self):
        async def cancel():
            task = asyncio.ensure_future(hold(1, asyncio.Event()))
            await _until(lambda: len(self._pipelines()) == 2)
            task.cancel()
            await task

        for main, error, status in [
            (lambda: fetch(-1), ValueError, V1Statuses.FAILED),
            (cancel, asyncio.CancelledError, V1Statuses.STOPPED),
        ]:
            anchor = self._on_laptop()
            with pytest.raises(error):
                asyncio.run(main())
            assert self._statuses(anchor) == [V1Statuses.RUNNING, status]

    def test_a_call_cancelled_while_its_run_starts_or_ends_still_ends_it(self):
        for request, status in [
            (self.run._wait, V1Statuses.SUCCEEDED),
            (self.init, V1Statuses.STOPPED),
        ]:
            anchor = self._on_laptop()
            blocked, release = threading.Event(), threading.Event()

            def block(**kwargs):
                blocked.set()
                release.wait(10)
                return self.run

            request.side_effect = block

            async def main():
                task = asyncio.ensure_future(hold(1))
                await _until(blocked.is_set)
                # The call waits for the request, even if it's cancelled again
                for _ in range(3):
                    task.cancel()
                    await asyncio.sleep(0.01)
                    assert not task.done()
                release.set()
                await task

            with pytest.raises(asyncio.CancelledError):
                asyncio.run(main())
            assert self._statuses(anchor) == [V1Statuses.RUNNING, status]

    def test_concurrent_async_calls_share_a_run(self):
        anchor = self._on_laptop()

        async def main():
            event = asyncio.Event()
            calls = asyncio.gather(hold(1, event), hold(2, event))
            await _until(lambda: len(self._pipelines()) == 2)
            event.set()
            return await calls

        assert asyncio.run(main()) == [2, 4]
        anchor.create.assert_called_once()
        assert self._pipelines() == ["anchor1", "anchor1"]
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]

    def _record_threads(self, **requests):
        """The thread of each request, given as `name=(mock, what it returns)`."""
        threads = {}

        def record(name, value):
            def call(*args, **kwargs):
                threads[name] = threading.get_ident()
                return value

            return call

        for name, (request, value) in requests.items():
            request.side_effect = record(name, value)
        return threads

    def test_an_async_calls_requests_stay_off_the_event_loop(self):
        anchor = self._on_laptop()
        threads = self._record_threads(
            create=(anchor.create, None),
            status=(anchor.log_status, None),
            init=(self.init, self.run),
            inputs=(self.run.log_inputs, None),
            outputs=(self.run.log_outputs, None),
            flush=(self.run._wait, None),
        )
        assert asyncio.run(hold(1)) == 2
        assert len(threads) == 6
        assert threading.get_ident() not in threads.values()

    def test_values_that_dont_encode_arent_logged(self):
        self._on_laptop()
        assert add(float("inf")) == float("inf")
        self.run.log_inputs.assert_called_once_with(async_req=False, b=1, timeout=10)
        cyclic = []
        cyclic.append(cyclic)
        self._on_laptop()
        assert add(cyclic, [])[0] is cyclic
        self.run.log_inputs.assert_called_with(async_req=False, b=[], timeout=10)
        # A local call's artifact is the caller's file
        self._on_laptop()
        assert save("model.pt").path == "model.pt"
        self.run.log_outputs.assert_not_called()

    def test_no_op_and_offline_local_calls_are_plain(self):
        for key in ("is_offline", "no_op"):
            with mock.patch.object(settings.CLIENT_CONFIG, key, True):
                assert driver(0) == 0
                with pytest.raises(OfflineError):
                    driver(1)
                with (
                    mock.patch("polyaxon._functions.op.in_threads") as in_threads,
                    pytest.raises(OfflineError),
                ):
                    asyncio.run(fetch(1))
                in_threads.assert_not_called()
        self.client_cls.assert_not_called()
        self.init.assert_not_called()

    def test_a_local_call_tracks_its_anchor(self):
        anchor = self._on_laptop()
        previous = mock.MagicMock()
        tracking.TRACKING_RUN = previous
        calls = []
        self.run._wait.side_effect = lambda **kwargs: calls.append("flush")
        anchor.log_status.side_effect = lambda status, **kwargs: calls.append(status)
        with local_call(driver.component):
            assert tracking.TRACKING_RUN is self.run
        self.init.assert_called_once_with(
            owner="acme", project="test", run_uuid="anchor1", collect_artifacts=True
        )
        self.run._wait.assert_called_once_with(sync_artifacts=True)
        # Its events are uploaded before it ends
        assert calls == [V1Statuses.RUNNING, "flush", V1Statuses.SUCCEEDED]
        assert tracking.TRACKING_RUN is previous

    def test_a_flush_that_fails_still_ends_the_anchor(self):
        anchor = self._on_laptop()
        self.run._wait.side_effect = OSError("disk full")
        assert driver(0) == 0
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        assert tracking.TRACKING_RUN is None

    def test_a_local_call_runs_as_a_pipeline(self):
        anchor = self._on_laptop()
        assert outer(4) == 5
        anchor.create.assert_called_once()
        # Its children's default queue
        assert self._anchor_spec(anchor).queue == "agent/cpu"
        # Its own remote calls, its nested call's and its threads'
        children = self.client.create.call_args_list
        assert len(children) == 6
        assert {(c.kwargs["pipeline"], c.kwargs["upstream"]) for c in children} == {
            ("anchor1", "anchor1")
        }
        # Synchronously: the process may exit right after the call
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        assert anchor.log_status.call_args.kwargs["async_req"] is False
        # Only the outermost call logs: not its nested `driver(1)`
        self.run.log_inputs.assert_called_once_with(async_req=False, n=4)
        self.run.log_outputs.assert_called_once_with(async_req=False, result=5)

    def test_threads_first_remote_calls_create_one_pipeline(self):
        # One client for all: the anchor is `uuid1` too
        with local_call(driver.component):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(add.submit, range(4)))
        created = [c.kwargs for c in self.client.create.call_args_list]
        assert sum(k.get("is_managed") is False for k in created) == 1
        children = [(k["pipeline"], k["upstream"]) for k in created if "upstream" in k]
        assert children == [("uuid1", "uuid1")] * 4

    def test_each_call_runs_its_own_pipeline(self):
        for _ in range(2):
            anchor = self._on_laptop()
            assert driver(1) == 1
            anchor.create.assert_called_once()
        assert self._pipelines() == ["anchor1", "anchor1"]
        # After a call, remote calls run standalone
        self.client_cls.side_effect = None
        add.submit(1)
        assert self.client.create.call_args.kwargs["pipeline"] is None

    def _relative_mount(self, **fields):
        # The laptop sends its mounts to the server: relative to the working folder
        cwd = os.getcwd()
        os.chdir(CODE_ROOT)
        self.addCleanup(os.chdir, cwd)
        return op(add.fn, image="img", mount=[".:code"], **fields)

    def test_a_mounted_call_uploads_its_code_once(self):
        uploader = mock.MagicMock()
        anchor = self._on_laptop(uploader=uploader)
        mounted = self._relative_mount(symlink_mode="resolve-safe")
        calls = []
        self.client.create.side_effect = lambda **kwargs: calls.append("child")
        with mock.patch(
            "polyaxon._functions.runs.upload_path",
            side_effect=lambda *a, **k: calls.append("upload"),
        ) as upload:
            with local_call(mounted.component):
                mounted.submit(1)
                mounted.submit(2)
        # Its children map their mounts from the anchor's
        assert self._anchor_spec(anchor).mount == [".:code"]
        self.client_cls.assert_any_call(
            owner="acme",
            project="test",
            run_uuid="anchor1",
            manual_exceptions_handling=True,
        )
        upload.assert_called_once_with(
            uploader, path_from=".", path_to="source/code", symlink_mode="resolve-safe"
        )
        # Its children never upload: they pick their code from the anchor's
        assert calls == ["upload", "child", "child"]
        assert "pending" not in self.client.create.call_args.kwargs
        anchor.approve.assert_not_called()

    def test_absolute_mounts_stay_on_the_laptop(self):
        anchor = self._on_laptop()
        mounted = op(add.fn, image="img", mount=[CODE_MOUNT])
        with local_call(mounted.component):
            with pytest.raises(SourceError, match="relative to the working") as e:
                mounted.submit(1)
        assert e.value.run_uuid == "anchor1"
        # No laptop path reaches the server; the call still ends as tracked
        assert self._anchor_spec(anchor).mount is None
        self.client.create.assert_not_called()
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]

    def test_an_anchor_that_didnt_start_fails_the_call(self):
        anchor = self._on_laptop()
        anchor.log_status.side_effect = [ApiException(status=400), None]
        ran = []
        with pytest.raises(PipelineError) as e:
            with local_call(driver.component):
                ran.append(True)
        assert ran == []
        assert str(e.value) == "Run `anchor1` of `driver` didn't start: ApiException."
        assert e.value.run_uuid == "anchor1"
        assert isinstance(e.value.__cause__, ApiException)
        self.client.create.assert_not_called()
        # Kept, and ended with the call
        anchor.create.assert_called_once()
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.FAILED]

    def test_an_anchor_that_didnt_start_isnt_created_again(self):
        # Calls that waited for it raise its error
        for failing in ("create", "status"):
            anchor = self._on_laptop()
            if failing == "create":
                anchor.create.side_effect = ApiException(status=500)
            else:
                anchor.log_status.side_effect = ApiException(status=400)
            pipeline = LocalPipeline(driver.component)
            errors = []
            for start in (pipeline.start, pipeline.start, pipeline.join):
                with pytest.raises((ApiException, PipelineError)) as e:
                    start()
                errors.append(e.value)
            # A remote call made outside the calls, too
            assert errors[0] is errors[1] is errors[2]
            anchor.create.assert_called_once()

    def test_overlapping_calls_wait_for_the_anchor(self):
        anchor = self._on_laptop()
        creating, release = threading.Event(), threading.Event()

        def create(**kwargs):
            creating.set()
            release.wait(5)

        anchor.create.side_effect = create
        entered = []

        def call(component, name):
            with local_call(component):
                entered.append(name)

        first = threading.Thread(target=call, args=(driver.component, "first"))
        first.start()
        creating.wait(5)
        other = threading.Thread(target=call, args=(add.component, "other"))
        other.start()
        other.join(0.1)
        assert entered == []
        release.set()
        first.join(5)
        other.join(5)
        assert sorted(entered) == ["first", "other"]
        anchor.create.assert_called_once()
        self.init.assert_called_once()

    def test_the_anchor_ends_with_the_call(self):
        for error, status in [
            (ValueError("bad"), V1Statuses.FAILED),
            (KeyboardInterrupt(), V1Statuses.STOPPED),
        ]:
            anchor = self._on_laptop()
            self.run.reset_mock()
            with pytest.raises(type(error)):
                with local_call(driver.component):
                    add.submit(1)
                    raise error
            assert self._statuses(anchor) == [V1Statuses.RUNNING, status]
            # Flushed, and `tracking` has its run back
            self.run._wait.assert_called_once_with(sync_artifacts=True)
            assert tracking.TRACKING_RUN is None

    def _start_other_call(self):
        """Another op call, in a thread: once released, it submits, then fails."""
        started, release, errors = threading.Event(), threading.Event(), []

        def other():
            try:
                with local_call(add.component):
                    started.set()
                    release.wait(5)
                    add.submit(2)
                    raise ValueError("bad")
            except Exception as e:
                errors.append(e)

        thread = threading.Thread(target=other)
        thread.start()
        started.wait(5)

        def finish():
            release.set()
            thread.join(5)
            return errors

        return finish

    def test_overlapping_calls_share_one_pipeline_until_the_last_ends(self):
        anchor = self._on_laptop()
        with local_call(driver.component):
            add.submit(1)
            finish_other = self._start_other_call()
        # The other call keeps it running
        assert self._statuses(anchor) == [V1Statuses.RUNNING]
        assert [type(e) for e in finish_other()] == [ValueError]
        assert self._pipelines() == ["anchor1", "anchor1"]
        # With the first call's status
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]

    def test_a_failed_first_call_ends_the_pipeline_at_once(self):
        anchor = self._on_laptop()
        with pytest.raises(KeyboardInterrupt):
            with local_call(driver.component):
                add.submit(1)
                finish_other = self._start_other_call()
                raise KeyboardInterrupt
        # Though another call runs: the server stops the pipeline's runs
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.STOPPED]
        # A call that starts now joins the ended pipeline: no second anchor
        with pytest.raises(PipelineError, match="its pipeline ended"):
            with local_call(add.component):
                pass
        [error] = finish_other()
        assert str(error) == "`driver` stopped: its pipeline ended."
        assert (error.run_uuid, error.status) == ("anchor1", V1Statuses.STOPPED)
        # Its remote call didn't escape the pipeline, and it ends once
        assert self._pipelines() == ["anchor1"]
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.STOPPED]

    def test_a_call_after_the_end_raises_the_end_not_a_remote_failure(self):
        self._on_laptop()
        mounted = op(add.fn, image="img", mount=[CODE_MOUNT])
        with pytest.raises(KeyboardInterrupt):
            with local_call(mounted.component):
                with pytest.raises(SourceError):
                    mounted.submit(1)
                finish_other = self._start_other_call()
                raise KeyboardInterrupt
        with pytest.raises(PipelineError) as e:
            with local_call(add.component):
                pass
        assert str(e.value) == "`add` stopped: its pipeline ended."
        finish_other()

    def test_an_end_that_cant_be_recorded(self):
        failures = [None, ApiException(status=503)]
        anchor = self._on_laptop()
        anchor.log_status.side_effect = failures
        with pytest.raises(PipelineError, match="Stop the run") as e:
            driver(1)
        assert e.value.run_uuid == "anchor1"
        assert isinstance(e.value.__cause__, ApiException)
        assert anchor.log_status.call_count == 2
        # While another error is on its way, that error stays
        anchor = self._on_laptop()
        anchor.log_status.side_effect = failures
        with pytest.raises(ValueError):
            with local_call(driver.component):
                add.submit(1)
                raise ValueError("bad")

    def test_a_remote_call_that_joins_an_ended_pipeline_raises(self):
        # It read the pipeline before the calls ended
        pipeline = LocalPipeline(driver.component)
        pipeline.end(V1Statuses.SUCCEEDED)
        with pytest.raises(PipelineError, match="succeeded: its pipeline ended"):
            pipeline.join()
        self.client_cls.assert_not_called()

    def test_remote_during_worker_import(self):
        with worker_import("pipelines.train:add"):
            with pytest.raises(DefinitionError, match="__main__"):
                add.remote(1)
        self.client_cls.assert_not_called()

    def test_remote_from_a_thread_during_worker_import(self):
        # A module that submits from a thread pool and waits during its import.
        with worker_import("pipelines.train:add"):
            with ThreadPoolExecutor(max_workers=1) as pool:
                with pytest.raises(DefinitionError, match="__main__"):
                    pool.submit(add.remote, 1).result()
        self.client_cls.assert_not_called()

    def _mount(self, **fields):
        # The first client creates and approves; the second uploads.
        self.client.owner, self.client.project = "acme", "test"
        self.uploader = mock.MagicMock()
        self.client_cls.side_effect = [self.client, self.uploader]
        self.client.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
        self.client.run_data = SimpleNamespace(
            outputs={"result": 3}, pending=V1RunPending.UPLOAD, settings=None
        )
        return op(add.fn, image="img", mount=[CODE_MOUNT], **fields)

    def test_uploads_with_its_own_client_then_approves(self):
        mounted = self._mount()
        calls = []
        self.client.approve.side_effect = lambda: calls.append("approve")
        with mock.patch(
            "polyaxon._functions.runs.upload_path",
            side_effect=lambda *a, **k: calls.append("upload"),
        ) as upload:
            assert mounted.remote(1, b=2) == 3
        assert self.client.create.call_args.kwargs["pending"] == V1RunPending.UPLOAD
        # A fresh client loads the run's store; uploading points it at the agent.
        self.client_cls.assert_called_with(
            owner="acme",
            project="test",
            run_uuid="uuid1",
            manual_exceptions_handling=True,
        )
        upload.assert_called_once_with(
            self.uploader, path_from=CODE_ROOT, path_to="code", symlink_mode="skip"
        )
        assert calls == ["upload", "approve"]
        self.uploader.approve.assert_not_called()
        self.uploader.get_statuses.assert_not_called()

    def test_uploads_with_the_functions_symlink_mode(self):
        mounted = self._mount(symlink_mode="resolve-safe")
        with mock.patch(
            "polyaxon._functions.runs.upload_path", return_value=None
        ) as upload:
            assert mounted.remote(1) == 3
        assert upload.call_args.kwargs["symlink_mode"] == "resolve-safe"

    def test_uploading_calls_ignore_the_schedule(self):
        mounted = self._mount(schedule=V1CronSchedule(cron="0 0 * * *"))
        with mock.patch("polyaxon._functions.runs.upload_path", return_value=None):
            assert mounted.remote(1) == 3
        kwargs = self.client.create.call_args.kwargs
        assert kwargs["pending"] == V1RunPending.UPLOAD
        compiled = OperationSpecification.compile_operation(kwargs["content"])
        assert compiled.schedule is None
        assert compiled.mount

    def test_a_build_uploads_to_the_builder(self):
        mounted = self._mount(build={"hubRef": "kaniko", "connection": "registry"})
        # The run waits on its image: the builder takes the upload and the approval
        builder = mock.MagicMock(owner="acme", project="test", run_uuid="build1")
        self.client_cls.side_effect = [self.client, builder, self.uploader]
        self.client.run_data.pending = V1RunPending.BUILD
        self.client.run_data.settings = SimpleNamespace(build={"uuid": "build1"})
        with mock.patch(
            "polyaxon._functions.runs.upload_path", return_value=None
        ) as upload:
            assert mounted.remote(1) == 3
        self.client_cls.assert_any_call(run_uuid="build1")
        self.client_cls.assert_called_with(
            owner="acme",
            project="test",
            run_uuid="build1",
            manual_exceptions_handling=True,
        )
        upload.assert_called_once_with(
            self.uploader, path_from=CODE_ROOT, path_to="code", symlink_mode="skip"
        )
        builder.approve.assert_called_once()
        self.client.approve.assert_not_called()

    def _upload_fails(self, **effect):
        mounted = self._mount()
        with mock.patch("polyaxon._functions.runs.upload_path", **effect):
            with pytest.raises(SourceError) as e:
                mounted.remote(1)
        assert e.value.run_uuid == "uuid1"
        # Marked failed on the platform client, never on the uploader; not approved.
        self.client.approve.assert_not_called()
        self.client.get_statuses.assert_not_called()
        self.uploader.log_failed.assert_not_called()
        self.client.log_failed.assert_called_once()
        return e.value, SimpleNamespace(**self.client.log_failed.call_args.kwargs)

    def test_empty_upload(self):
        error, condition = self._upload_fails(
            return_value=("UploadEmpty", "Upload is empty")
        )
        assert str(error) == "Upload is empty"
        assert condition.reason == "UploadEmpty"
        assert condition.message == "Upload is empty"

    def test_upload_error_reports_the_type_only(self):
        error, condition = self._upload_fails(side_effect=ApiException(status=500))
        assert str(error) == "Uploading `{}` failed: ApiException.".format(CODE_ROOT)
        assert error.__cause__ is None and error.__suppress_context__
        # The status reads as `polyaxon ops upload --sync-failure` writes it.
        assert condition.reason == "OperationCli"
        assert condition.message == UPLOAD_FAILED_MESSAGE

    def test_upload_client_error_keeps_its_message(self):
        # Such as the links the walk rejects in `error` mode
        error, condition = self._upload_fails(
            side_effect=PolyaxonClientException("Symlinks found: `a`.")
        )
        assert str(error) == "Uploading `{}` failed: Symlinks found: `a`.".format(
            CODE_ROOT
        )
        assert condition.message == UPLOAD_FAILED_MESSAGE

    def test_approve_error_is_not_a_source_error(self):
        mounted = self._mount()
        self.client.approve.side_effect = ApiException(status=403)
        with mock.patch("polyaxon._functions.runs.upload_path", return_value=None):
            with pytest.raises(ApiException):
                mounted.remote(1)
        self.client.log_failed.assert_not_called()

    def _run_aio(self, call):
        # No wait between two polls
        with mock.patch.object(settings.CLIENT_CONFIG, "watch_interval", 0):
            return asyncio.run(call)

    def test_aio_remote_returns_the_value_or_raises(self):
        for function in (add, fetch):
            self._finish(V1Statuses.SUCCEEDED, {"result": 3})
            assert self._run_aio(function.aio.remote(1)) == 3
            self._finish(V1Statuses.FAILED, None, _failure("ValueError: bad"))
            with pytest.raises(InvocationFailed) as e:
                self._run_aio(function.aio.remote(1))
            assert e.value.remote_type == "ValueError"
        assert self.client.create.call_count == 4

    def test_aio_submit_then_attach(self):
        self._finish(V1Statuses.SUCCEEDED, {"result": 3})

        async def main():
            invocation = await add.aio.submit(1, b=2)
            assert isinstance(invocation, AsyncInvocation)
            assert invocation.uuid == "uuid1"
            assert invocation.client is self.client
            self.client.get_statuses.assert_not_called()
            assert await invocation.status() == V1Statuses.RUNNING
            assert await invocation.wait() == V1Statuses.SUCCEEDED
            # Waiting reads no outputs
            self.client.refresh_data.assert_not_called()
            await invocation.cancel()
            self.client.stop.assert_called_once_with()

            self.client.get_statuses.side_effect = [(V1Statuses.RUNNING, [])]
            with pytest.raises(WaitTimeout):
                await invocation.result(timeout=0)
            self._finish(V1Statuses.SUCCEEDED, {"result": 3})
            assert await add.aio.attach("uuid1").result() == 3

        self._run_aio(main())
        self.client.create.assert_called_once()

    def test_aio_requests_stay_off_the_event_loop(self):
        threads = self._record_threads(
            create=(self.client.create, None),
            status=(self.client.get_statuses, (V1Statuses.SUCCEEDED, [])),
            outputs=(self.client.refresh_data, None),
            stop=(self.client.stop, None),
        )

        async def main():
            invocation = await add.aio.submit(1)
            await invocation.result()
            await invocation.cancel()

        asyncio.run(main())
        assert len(threads) == 4
        assert threading.get_ident() not in threads.values()

    def test_aio_awaits_an_invocation_argument_once(self):
        for wrap in (Invocation, lambda *args: AsyncInvocation(Invocation(*args))):
            upstream = mock.MagicMock(run_uuid="upstream1")
            upstream.get_statuses.return_value = (V1Statuses.SUCCEEDED, [])
            upstream.run_data = SimpleNamespace(outputs={"result": 2})
            asyncio.run(add.aio.submit(1, b=wrap(upstream, add.component)))
            upstream.get_statuses.assert_called_once_with()
            upstream.refresh_data.assert_called_once_with()
            params = self.client.create.call_args.kwargs["content"].params
            assert params["b"].to_dict() == {
                "ref": "runs.upstream1",
                "value": "outputs.result",
                "verbatim": True,
            }

    def test_concurrent_aio_calls_share_a_pods_pipeline(self):
        get_run = self._in_pod()

        async def main():
            return await asyncio.gather(*(add.aio.remote(i) for i in range(4)))

        assert asyncio.run(main()) == [3] * 4
        get_run.assert_called_once()
        assert self._pipelines() == ["parent1"] * 4

    def test_a_cancelled_submission_stays_in_its_pipeline(self):
        # Also when the op catches the cancellation, as a timeout, and returns
        for catch, status in [
            (False, V1Statuses.STOPPED),
            (True, V1Statuses.SUCCEEDED),
        ]:
            anchor = self._on_laptop()
            submitting, ended = threading.Event(), threading.Event()

            def get_client():
                submitting.set()
                ended.wait(10)
                return self.client

            async def main():
                task = asyncio.ensure_future(relay(1, catch))
                await _until(submitting.is_set)
                task.cancel()
                await asyncio.wait([task])
                ended.set()

            with mock.patch("polyaxon._functions.operation.get_client", get_client):
                asyncio.run(main())
            assert self._statuses(anchor) == [V1Statuses.RUNNING, status]
            # The pipeline ended first: the call doesn't run on its own
            self.client.create.assert_not_called()

    def test_a_call_awaiting_an_argument_stays_in_its_pipeline(self):
        self._on_laptop()
        upstream = mock.MagicMock(run_uuid="upstream1")
        upstream.run_data = SimpleNamespace(outputs={"result": 2})
        waiting, ended = threading.Event(), threading.Event()

        def get_statuses():
            waiting.set()
            ended.wait(10)
            return V1Statuses.SUCCEEDED, []

        upstream.get_statuses.side_effect = get_statuses

        async def main():
            owner = asyncio.ensure_future(hold(1, asyncio.Event()))
            await _until(self._pipelines)
            call = asyncio.ensure_future(
                add.aio.submit(1, b=Invocation(upstream, add.component))
            )
            await _until(waiting.is_set)
            owner.cancel()
            await asyncio.wait([owner])
            ended.set()
            with pytest.raises(PipelineError, match="its pipeline ended"):
                await call

        asyncio.run(main())
        # Only the owner's own call
        assert self._pipelines() == ["anchor1"]

    def test_aio_uploads_mounts_then_approves(self):
        mounted = self._mount()
        with mock.patch(
            "polyaxon._functions.runs.upload_path", return_value=None
        ) as upload:
            assert asyncio.run(mounted.aio.remote(1, b=2)) == 3
        upload.assert_called_once()
        self.client.approve.assert_called_once()

        mounted = self._mount()
        with mock.patch(
            "polyaxon._functions.runs.upload_path",
            return_value=("UploadEmpty", "Upload is empty"),
        ):
            with pytest.raises(SourceError, match="Upload is empty"):
                asyncio.run(mounted.aio.remote(1))
        self.client.approve.assert_called_once()
