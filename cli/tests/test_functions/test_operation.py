from concurrent.futures import ThreadPoolExecutor
import itertools
import pytest
import threading
from types import SimpleNamespace
from unittest import mock

from polyaxon import settings
from polyaxon._client.uploads import UPLOAD_FAILED_MESSAGE
from polyaxon._constants.metadata import META_ANCHOR
from polyaxon._flow.run.enums import V1RunPending
from polyaxon._functions.operation import worker_import
from polyaxon._functions.pipeline import (
    LocalPipeline,
    local_call,
    set_pipeline_settings,
)
from polyaxon._schemas.lifecycle import V1StatusCondition, V1Statuses
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import ApiException, PolyaxonClientException
from polyaxon.functions import (
    DefinitionError,
    Invocation,
    InvocationFailed,
    InvocationSkipped,
    InvocationStopped,
    OfflineError,
    PipelineError,
    SourceError,
    WaitTimeout,
    op,
)
from tests.test_functions.utils import CODE_MOUNT, CODE_ROOT
from traceml import tracking


@op(image="img")
def add(a: int, b: int = 1, timeout: int = 10) -> int:
    return a + b


@op(image="img")
def driver(n: int = 1) -> int:
    for i in range(n):
        add.submit(i)
    return n


@op(image="img", pipeline={"queue": "agent/cpu"})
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
            ("_pipeline_settings", {}),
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
        assert "meta_info" not in kwargs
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

    def test_retries_wrapped_5xx_only(self):
        self.client.get_statuses.side_effect = [
            _client_error(502),
            (V1Statuses.SUCCEEDED, []),
        ]
        self.client.run_data = SimpleNamespace(outputs={"result": 2})
        assert add.remote(1) == 2

        self.client.get_statuses.side_effect = [_client_error(404)]
        with pytest.raises(PolyaxonClientException):
            add.remote(1)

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

    def test_offline_and_no_op(self):
        for key in ("is_offline", "no_op"):
            with mock.patch.object(settings.CLIENT_CONFIG, key, True):
                with pytest.raises(OfflineError):
                    add.remote(1)
        self.client_cls.assert_not_called()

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
        return self.client.client.runs_v1.get_run

    def _pipelines(self):
        return [c.kwargs["pipeline"] for c in self.client.create.call_args_list]

    def _holder(self, *statuses):
        holder = mock.MagicMock(owner="acme", project="test", run_uuid="holder1")
        holder.get_statuses.side_effect = statuses or [(V1Statuses.RUNNING, [])]
        return holder

    def test_first_nested_call_anchors_a_pipeline(self):
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(name="train", pipeline=None)
        holder = self._holder()
        self.client_cls.side_effect = [self.client, holder, self.client]
        assert add.remote(1) == 3
        assert add.remote(2) == 3
        holder.create.assert_called_once_with(
            name="train",
            content={"run": {"kind": "dag"}},
            meta_info={META_ANCHOR: "parent1"},
            pending=None,
        )
        get_run.assert_called_once_with("acme", "testing", "parent1")
        assert self._pipelines() == ["holder1", "holder1"]

    def test_holder_takes_the_pipeline_settings(self):
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(name="train", pipeline=None)
        holder = self._holder()
        self.client_cls.side_effect = [self.client, holder]
        set_pipeline_settings({"queue": "agent/cpu", "concurrency": 4})
        assert add.remote(1) == 3
        holder.create.assert_called_once_with(
            name="train",
            content={"queue": "agent/cpu", "run": {"kind": "dag", "concurrency": 4}},
            meta_info={META_ANCHOR: "parent1"},
            pending=None,
        )

    def test_a_pods_pipeline_that_didnt_start(self):
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(name="train", pipeline=None)
        failed = _condition(V1Statuses.FAILED, "SchedulerPrepare", "Failed to compile.")
        holder = self._holder((V1Statuses.COMPILED, []), (V1Statuses.FAILED, [failed]))
        self.client_cls.side_effect = [self.client, holder, self.client]
        with pytest.raises(PipelineError) as e:
            add.remote(1)
        assert str(e.value) == (
            "Pipeline `holder1` didn't start (last status `failed`): "
            "SchedulerPrepare: Failed to compile."
        )
        assert e.value.run_uuid == "holder1"
        assert e.value.status == V1Statuses.FAILED
        # The pod may have joined it: no other pipeline, no child
        with pytest.raises(PipelineError) as again:
            add.remote(2)
        assert again.value is e.value
        holder.create.assert_called_once()
        self.client.create.assert_not_called()

    def test_children_join_the_runs_manual_pipeline(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            SimpleNamespace(meta_info={META_ANCHOR: "anchor1"}),
        ]
        assert add.remote(1) == 3
        get_run.assert_called_with("acme", "testing", "pipeline1")
        assert self._pipelines() == ["pipeline1"]
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"
        self.client_cls.assert_called_once_with(
            owner="acme", project="testing", run_uuid=None
        )

    def test_dag_op_children_stay_standalone(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="dag1", kind="dag")),
            SimpleNamespace(meta_info=None),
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

    def test_mounted_children_need_a_manual_pipeline(self):
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(
            pipeline=SimpleNamespace(uuid="matrix1", kind="matrix")
        )
        mounted = op(add.fn, image="img", mount=[CODE_MOUNT])
        with pytest.raises(SourceError, match="manual pipeline") as e:
            mounted.remote(1)
        assert e.value.run_uuid is None
        self.client.create.assert_not_called()

    def test_a_built_mounted_child_in_a_pipeline_raises(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            SimpleNamespace(meta_info={META_ANCHOR: "anchor1"}),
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
        get_run.return_value = SimpleNamespace(name="train", pipeline=None)
        # One client for all: the pipeline reads it running
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(add.submit, range(4)))
        get_run.assert_called_once()
        holders = [
            c
            for c in self.client.create.call_args_list
            if META_ANCHOR in (c.kwargs.get("meta_info") or {})
        ]
        assert len(holders) == 1

    def test_lookup_errors_are_not_cached(self):
        get_run = self._in_pod()
        get_run.side_effect = [
            ApiException(status=503),
            SimpleNamespace(pipeline=SimpleNamespace(uuid="pipeline1", kind="dag")),
            SimpleNamespace(meta_info={META_ANCHOR: "anchor1"}),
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
        get_run = self._in_pod()
        get_run.return_value = SimpleNamespace(name="train", pipeline=None)
        holder = self._holder()
        self.client_cls.side_effect = [self.client, holder]
        assert driver(1) == 1
        # The pod's run anchors it: the call isn't a run
        assert holder.create.call_args.kwargs["meta_info"] == {META_ANCHOR: "parent1"}
        assert self.client.create.call_args.kwargs["upstream"] == "parent1"

    def _on_laptop(self, *statuses, uploader=None):
        """A local call's clients: its anchor's, its first child's, its pipeline's
        (and uploader's), then its other children's."""
        anchor = mock.MagicMock(owner="acme", project="test", run_uuid="anchor1")
        holder = self._holder(*statuses)
        first = [anchor, self.client, holder] + ([uploader] if uploader else [])
        self.client_cls.side_effect = itertools.chain(
            first, itertools.repeat(self.client)
        )
        return anchor, holder

    @staticmethod
    def _statuses(client):
        create_status = client.client.runs_v1.create_run_status
        return [
            c.kwargs["body"]["condition"].type for c in create_status.call_args_list
        ]

    def test_a_local_call_without_remote_calls_is_a_run(self):
        anchor, holder = self._on_laptop()
        assert driver(0) == 0
        anchor.create.assert_called_once_with(name="driver", is_managed=False)
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        holder.create.assert_not_called()

    def test_a_local_call_logs_its_inputs_and_result(self):
        self._on_laptop()
        assert add(2, b=3) == 5
        # With the defaults, as `bind` stores them
        self.run.log_inputs.assert_called_once_with(
            async_req=False, a=2, b=3, timeout=10
        )
        self.run.log_outputs.assert_called_once_with(async_req=False, result=5)

    def test_values_that_dont_encode_arent_logged(self):
        self._on_laptop()
        assert add(float("inf")) == float("inf")
        self.run.log_inputs.assert_called_once_with(async_req=False, b=1, timeout=10)
        self.run.log_outputs.assert_not_called()

    def test_no_op_and_offline_local_calls_are_plain(self):
        for key in ("is_offline", "no_op"):
            with mock.patch.object(settings.CLIENT_CONFIG, key, True):
                assert driver(0) == 0
                with pytest.raises(OfflineError):
                    driver(1)
        self.client_cls.assert_not_called()
        self.init.assert_not_called()

    def test_a_local_call_tracks_its_anchor(self):
        anchor, _ = self._on_laptop()
        previous = mock.MagicMock()
        tracking.TRACKING_RUN = previous
        calls = []
        self.run._wait.side_effect = lambda **kwargs: calls.append("flush")
        anchor.client.runs_v1.create_run_status.side_effect = lambda *args, **kwargs: (
            calls.append(kwargs["body"]["condition"].type)
        )
        with local_call(driver.component, {}):
            assert tracking.TRACKING_RUN is self.run
        self.init.assert_called_once_with(
            owner="acme", project="test", run_uuid="anchor1", collect_artifacts=True
        )
        self.run._wait.assert_called_once_with(sync_artifacts=True)
        # Its events are uploaded before it ends
        assert calls == [V1Statuses.RUNNING, "flush", V1Statuses.SUCCEEDED]
        assert tracking.TRACKING_RUN is previous

    def test_a_flush_that_fails_still_ends_the_anchor(self):
        anchor, _ = self._on_laptop()
        self.run._wait.side_effect = OSError("disk full")
        assert driver(0) == 0
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        assert tracking.TRACKING_RUN is None

    def test_a_local_call_runs_as_a_pipeline(self):
        anchor, holder = self._on_laptop()
        assert outer(4) == 5
        anchor.create.assert_called_once_with(name="outer", is_managed=False)
        holder.create.assert_called_once_with(
            name="outer",
            content={"queue": "agent/cpu", "run": {"kind": "dag"}},
            meta_info={META_ANCHOR: "anchor1"},
            pending=None,
        )
        # Its own remote calls, its nested call's and its threads'
        children = self.client.create.call_args_list
        assert len(children) == 6
        assert {(c.kwargs["pipeline"], c.kwargs["upstream"]) for c in children} == {
            ("holder1", "anchor1")
        }
        # Synchronously: the process may exit right after the call
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]
        create_status = anchor.client.runs_v1.create_run_status
        assert "async_req" not in create_status.call_args.kwargs
        # Only the outermost call logs: not its nested `driver(1)`
        self.run.log_inputs.assert_called_once_with(async_req=False, n=4)
        self.run.log_outputs.assert_called_once_with(async_req=False, result=5)

    def test_threads_first_remote_calls_create_one_pipeline(self):
        # One client for all, `uuid1`: the pipeline reads it running
        self.client.get_statuses.return_value = (V1Statuses.RUNNING, [])
        with local_call(driver.component, {}):
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(add.submit, range(4)))
        created = [c.kwargs for c in self.client.create.call_args_list]
        assert sum(k.get("is_managed") is False for k in created) == 1
        assert sum(META_ANCHOR in k.get("meta_info", {}) for k in created) == 1
        children = [(k["pipeline"], k["upstream"]) for k in created if "upstream" in k]
        assert children == [("uuid1", "uuid1")] * 4

    def test_each_call_runs_its_own_pipeline(self):
        for _ in range(2):
            anchor, holder = self._on_laptop()
            assert driver(1) == 1
            anchor.create.assert_called_once()
            holder.create.assert_called_once()
        # After a call, remote calls run standalone
        self.client_cls.side_effect = None
        add.submit(1)
        assert self.client.create.call_args.kwargs["pipeline"] is None

    def test_a_mounted_call_uploads_its_code_once(self):
        uploader = mock.MagicMock()
        _, holder = self._on_laptop(uploader=uploader)
        mounted = op(
            add.fn, image="img", mount=[CODE_MOUNT], symlink_mode="resolve-safe"
        )
        calls = []
        holder.approve.side_effect = lambda: calls.append("approve")
        self.client.create.side_effect = lambda **kwargs: calls.append("child")
        with mock.patch(
            "polyaxon._functions.runs.upload_path",
            side_effect=lambda *a, **k: calls.append("upload"),
        ) as upload:
            with local_call(mounted.component, {}):
                mounted.submit(1)
                mounted.submit(2)
        kwargs = holder.create.call_args.kwargs
        assert kwargs["content"]["mount"] == [{"from": CODE_ROOT, "to": "code"}]
        assert kwargs["pending"] == V1RunPending.UPLOAD
        self.client_cls.assert_any_call(
            owner="acme",
            project="test",
            run_uuid="holder1",
            manual_exceptions_handling=True,
        )
        upload.assert_called_once_with(
            uploader, path_from=CODE_ROOT, path_to="code", symlink_mode="resolve-safe"
        )
        # Its runs never upload: they pick their code from the pipeline's
        assert calls == ["upload", "approve", "child", "child"]
        assert "pending" not in self.client.create.call_args.kwargs

    def test_a_pipeline_that_didnt_start_fails_the_calls_remote_calls(self):
        failed = _condition(V1Statuses.FAILED, "SchedulerPrepare", "Failed to compile.")
        # It failed, or reading its status did: either way the anchor may have
        # joined it, so no other pipeline
        for status, cause in [
            ((V1Statuses.FAILED, [failed]), type(None)),
            (_client_error(429), PolyaxonClientException),
        ]:
            _, holder = self._on_laptop(status)
            errors = []
            with local_call(driver.component, {}):
                for i in range(2):
                    with pytest.raises(PipelineError) as e:
                        add.submit(i)
                    errors.append(e.value)
                # Its anchor runs: a local fallback goes on
                assert add(1) == 2
            assert errors[0] is errors[1]
            assert errors[0].run_uuid == "holder1"
            assert type(errors[0].__cause__) is cause
            holder.create.assert_called_once()
            self.client.create.assert_not_called()

    def test_an_anchor_that_didnt_start_fails_the_call(self):
        anchor, holder = self._on_laptop()
        create_status = anchor.client.runs_v1.create_run_status
        create_status.side_effect = [ApiException(status=400), None]
        ran = []
        with pytest.raises(PipelineError) as e:
            with local_call(driver.component, {}):
                ran.append(True)
        assert ran == []
        assert str(e.value) == "Run `anchor1` of `driver` didn't start: ApiException."
        assert e.value.run_uuid == "anchor1"
        assert isinstance(e.value.__cause__, ApiException)
        # No pipeline would count a created anchor against its concurrency
        holder.create.assert_not_called()
        self.client.create.assert_not_called()
        # Kept, and ended with the call
        anchor.create.assert_called_once()
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.FAILED]

    def test_an_anchor_that_didnt_start_isnt_created_again(self):
        # Calls that waited for it raise its error
        for failing in ("create", "status"):
            anchor, _ = self._on_laptop()
            if failing == "create":
                anchor.create.side_effect = ApiException(status=500)
            else:
                create_status = anchor.client.runs_v1.create_run_status
                create_status.side_effect = ApiException(status=400)
            pipeline = LocalPipeline(driver.component, {})
            errors = []
            for start in (pipeline.start, pipeline.start, pipeline.join):
                with pytest.raises((ApiException, PipelineError)) as e:
                    start()
                errors.append(e.value)
            # A remote call made outside the calls, too
            assert errors[0] is errors[1] is errors[2]
            anchor.create.assert_called_once()

    def test_overlapping_calls_wait_for_the_anchor(self):
        anchor, _ = self._on_laptop()
        creating, release = threading.Event(), threading.Event()

        def create(**kwargs):
            creating.set()
            release.wait(5)

        anchor.create.side_effect = create
        entered = []

        def call(component, name):
            with local_call(component, {}):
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

    def test_a_pipeline_that_doesnt_start_in_time(self):
        self._on_laptop((V1Statuses.CREATED, []))
        with mock.patch("polyaxon._functions.pipeline.PIPELINE_START_TIMEOUT", 0):
            with pytest.raises(PipelineError, match="last status `created`") as e:
                driver(1)
        assert e.value.status == V1Statuses.CREATED
        self.sleep.assert_not_called()

    def test_the_anchor_ends_with_the_call(self):
        for error, status in [
            (ValueError("bad"), V1Statuses.FAILED),
            (KeyboardInterrupt(), V1Statuses.STOPPED),
        ]:
            anchor, _ = self._on_laptop()
            self.run.reset_mock()
            with pytest.raises(type(error)):
                with local_call(driver.component, {}):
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
                with local_call(add.component, {}):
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
        anchor, holder = self._on_laptop()
        with local_call(driver.component, {}):
            add.submit(1)
            finish_other = self._start_other_call()
        # The other call keeps it running
        assert self._statuses(anchor) == [V1Statuses.RUNNING]
        assert [type(e) for e in finish_other()] == [ValueError]
        holder.create.assert_called_once()
        assert self._pipelines() == ["holder1", "holder1"]
        # With the first call's status
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.SUCCEEDED]

    def test_a_failed_first_call_ends_the_pipeline_at_once(self):
        anchor, _ = self._on_laptop()
        with pytest.raises(KeyboardInterrupt):
            with local_call(driver.component, {}):
                add.submit(1)
                finish_other = self._start_other_call()
                raise KeyboardInterrupt
        # Though another call runs: the server stops the pipeline's runs
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.STOPPED]
        # A call that starts now joins the ended pipeline: no second anchor
        with pytest.raises(PipelineError, match="its pipeline ended"):
            with local_call(add.component, {}):
                pass
        [error] = finish_other()
        assert str(error) == "`driver` stopped: its pipeline ended."
        assert (error.run_uuid, error.status) == ("holder1", V1Statuses.STOPPED)
        # Its remote call didn't escape the pipeline, and it ends once
        assert self._pipelines() == ["holder1"]
        assert self._statuses(anchor) == [V1Statuses.RUNNING, V1Statuses.STOPPED]

    def test_a_call_after_the_end_raises_the_end_not_a_remote_failure(self):
        failed = _condition(V1Statuses.FAILED, "SchedulerPrepare", "Failed to compile.")
        self._on_laptop((V1Statuses.FAILED, [failed]))
        with pytest.raises(KeyboardInterrupt):
            with local_call(driver.component, {}):
                with pytest.raises(PipelineError, match="didn't start"):
                    add.submit(1)
                finish_other = self._start_other_call()
                raise KeyboardInterrupt
        with pytest.raises(PipelineError) as e:
            with local_call(add.component, {}):
                pass
        assert str(e.value) == "`driver` stopped: its pipeline ended."
        finish_other()

    def test_status_writes_retry_server_errors(self):
        anchor, _ = self._on_laptop()
        create_status = anchor.client.runs_v1.create_run_status
        create_status.side_effect = [
            None,
            ApiException(status=503),
            ApiException(status=502),
            None,
        ]
        assert driver(1) == 1
        assert (
            self._statuses(anchor) == [V1Statuses.RUNNING] + [V1Statuses.SUCCEEDED] * 3
        )
        # Each retry sends the same condition, its time included
        first, *others = [
            c.kwargs["body"]["condition"] for c in create_status.call_args_list[1:]
        ]
        assert all(c is first for c in others)
        interval = settings.CLIENT_CONFIG.watch_interval
        assert self.sleep.call_args_list == [mock.call(interval)] * 2

    def test_an_end_that_cant_be_recorded(self):
        # After its retries
        failures = [None] + [ApiException(status=503)] * 3
        anchor, _ = self._on_laptop()
        create_status = anchor.client.runs_v1.create_run_status
        create_status.side_effect = failures
        with pytest.raises(PipelineError, match="Stop the run") as e:
            driver(1)
        assert e.value.run_uuid == "anchor1"
        assert isinstance(e.value.__cause__, ApiException)
        assert create_status.call_count == 4
        # While another error is on its way, that error stays
        anchor, _ = self._on_laptop()
        create_status = anchor.client.runs_v1.create_run_status
        create_status.side_effect = failures
        with pytest.raises(ValueError):
            with local_call(driver.component, {}):
                add.submit(1)
                raise ValueError("bad")

    def test_remote_calls_after_the_last_call_run_standalone(self):
        # One that read the pipeline before the calls ended
        pipeline = LocalPipeline(driver.component, {})
        pipeline.end(V1Statuses.SUCCEEDED)
        assert pipeline.join() == (None, None)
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
        self.uploader.client.runs_v1.create_run_status.assert_not_called()
        create_status = self.client.client.runs_v1.create_run_status
        create_status.assert_called_once()
        assert create_status.call_args.args == ("acme", "test", "uuid1")
        assert "async_req" not in create_status.call_args.kwargs
        condition = create_status.call_args.kwargs["body"]["condition"]
        assert condition.type == V1Statuses.FAILED
        return e.value, condition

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

    def test_failed_status_write_still_raises(self):
        self.client.client.runs_v1.create_run_status.side_effect = ApiException(
            status=403
        )
        error, _ = self._upload_fails(return_value=("UploadEmpty", "Upload is empty"))
        assert str(error) == "Upload is empty"

    def test_approve_error_is_not_a_source_error(self):
        mounted = self._mount()
        self.client.approve.side_effect = ApiException(status=403)
        with mock.patch("polyaxon._functions.runs.upload_path", return_value=None):
            with pytest.raises(ApiException):
                mounted.remote(1)
        self.client.client.runs_v1.create_run_status.assert_not_called()
