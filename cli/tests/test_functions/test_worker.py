import asyncio
import json
import os
import pytest
import shutil
import sys
import tempfile
import textwrap
from unittest import mock

from click.testing import CliRunner

from polyaxon import settings
from polyaxon._cli.services.fn import fn
from polyaxon._contexts import paths as ctx_paths
from polyaxon._functions.exceptions import (
    ArgumentError,
    DefinitionError,
    SerializationError,
)
from polyaxon._functions.types import INLINE_LIMIT
from polyaxon._functions.worker import (
    AUTH_ERROR,
    SCRIPT_MODULE,
    TERMINATION_LIMIT,
    encode_result,
    load_callable,
    run_worker,
    write_termination_message,
)
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import ApiException, PolyaxonContainerException
from traceml.artifacts import V1ArtifactKind


JOBS = """
import asyncio
from typing import List, NamedTuple, Optional

from polyaxon.functions import Artifact, op


@op(image="img")
def save(path: str) -> Artifact:
    return Artifact(path)


class Scores(NamedTuple):
    loss: float
    model: Artifact


def fit(path: str) -> Scores:
    return Scores(0.5, Artifact(path))


class Pair(NamedTuple):
    a: str
    b: str


def pair(text: str) -> Pair:
    return Pair(text, text)


class Response(NamedTuple):
    result: int


def respond() -> Response:
    return Response(7)


@op(image="img")
def read(model: Artifact, base: Optional[Artifact] = None) -> dict:
    return {"path": model.path, "base": base and base.path}


def forward(model: Artifact) -> Artifact:
    return model


def read_all(models: List[Artifact]) -> list:
    return [model.path for model in models]


def forward_last(models: List[Artifact]) -> Artifact:
    return models[-1]


@op(image="img")
def add(a: int, b: int = 1) -> int:
    return a + b


@op(image="img", concurrency=2)
def fan(x: int) -> int:
    return x


@op(image="img")
async def fetch(x: int) -> int:
    await asyncio.sleep(0)
    if x < 0:
        raise ValueError("negative")
    return x * 2


async def plain_fetch(x: int) -> int:
    return x * 2


def echo(data, other=None):
    return {"data": data, "other": other}


def repeat(text: str, times: int) -> str:
    return text * times


def stale_hint() -> str:
    return "bad"


def numeric_string() -> int:
    return "5"


def secret() -> int:
    return {"token": "s3cr3t"}


def boom(x: int) -> int:
    raise ValueError("bad input")


def returns_set():
    return {1}


not_a_function = 1
"""

TOPLEVEL = """
from fnpkg.jobs import add

add.remote(1)
"""

SCRIPT = """
from polyaxon.functions import op


@op(image="img")
def double(x: int) -> int:
    return 2 * x


if __name__ == "__main__":
    raise SystemExit("must not run in the worker")
"""


def _write_files(root, files):
    for path, content in files:
        path = os.path.join(root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(textwrap.dedent(content))


class WorkspaceTestCase(BaseTestCase):
    """Runs each test in a temporary cwd holding `fnpkg/` and `scripts/run.py`."""

    def setUp(self):
        super().setUp()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        _write_files(
            directory,
            [
                ("fnpkg/__init__.py", ""),
                ("fnpkg/jobs.py", JOBS),
                ("fnpkg/toplevel.py", TOPLEVEL),
                ("scripts/run.py", SCRIPT),
            ],
        )
        cwd = os.getcwd()
        os.chdir(directory)
        self.addCleanup(os.chdir, cwd)
        path_patcher = mock.patch.object(sys, "path", list(sys.path))
        path_patcher.start()
        self.addCleanup(path_patcher.stop)
        self.addCleanup(self._forget_modules)

    @staticmethod
    def _forget_modules():
        for name in list(sys.modules):
            if name == SCRIPT_MODULE or name.split(".")[0] == "fnpkg":
                del sys.modules[name]


@pytest.mark.functions_mark
class TestLoadCallable(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        # Without NO_OP, calling a loaded op is a run
        patcher = mock.patch.object(settings.CLIENT_CONFIG, "no_op", True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_module_ref_returns_the_op(self):
        target = load_callable("fnpkg.jobs:add")
        assert target(2, 3) == 5
        assert target.ref == "fnpkg.jobs:add"

    def test_script_ref_skips_main_block(self):
        target = load_callable("scripts/run.py:double")
        assert target(4) == 8

    def test_working_directory_shadows_an_older_copy(self):
        # An image with `PYTHONPATH=/app:.`: the upload is on the path, behind `/app`.
        image_app = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, image_app)
        _write_files(
            image_app,
            [
                ("fnpkg/__init__.py", ""),
                ("fnpkg/jobs.py", "def add(a, b):\n    return 'old'\n"),
            ],
        )
        sys.path[:0] = [image_app, os.getcwd()]
        assert load_callable("fnpkg.jobs:add")(2, 3) == 5
        assert sys.path.index(os.getcwd()) == 0

    def test_invalid_refs(self):
        for ref, message in [
            ("fnpkg.jobs", "Invalid ref"),
            (":add", "Invalid ref"),
            ("fnpkg.jobs:missing", "isn't a function"),
            ("fnpkg.jobs:not_a_function", "isn't a function"),
        ]:
            with pytest.raises(PolyaxonContainerException, match=message):
                load_callable(ref)


@pytest.mark.functions_mark
class TestRunWorker(WorkspaceTestCase):
    def setUp(self):
        super().setUp()
        # `run_worker` turns bytecode off for the process and its children
        bytecode = mock.patch.object(sys, "dont_write_bytecode", False)
        bytecode.start()
        self.addCleanup(bytecode.stop)
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        # The worker runs in a pod: the function's call isn't a laptop run
        managed = mock.patch.object(settings.CLIENT_CONFIG, "is_managed", True)
        managed.start()
        self.addCleanup(managed.stop)
        patcher = mock.patch("polyaxon._functions.worker.tracking.init")
        self.init = patcher.start()
        self.addCleanup(patcher.stop)
        self.client = self.init.return_value
        self.client.run_uuid = "uuid1"
        self.client.run_data.inputs = {"a": 2, "b": 3, "x": 1, "ctx": "v"}
        # No declared `result`: published unchecked
        self.client.run_data.content = None
        info = mock.patch(
            "polyaxon._functions.worker.get_run_info",
            return_value=("acme", "testing", "uuid1"),
        )
        info.start()
        self.addCleanup(info.stop)

    def _published(self):
        return [c.kwargs for c in self.client.log_outputs.call_args_list]

    def test_success_publishes_result_synchronously(self):
        run_worker("fnpkg.jobs:add")
        assert self._published() == [{"async_req": False, "result": 5}]

    def test_client_is_bound_to_the_pods_run(self):
        # Never a run saved in a `.polyaxon/` folder the image may carry.
        run_worker("fnpkg.jobs:add")
        self.init.assert_called_once_with(
            owner="acme", project="testing", run_uuid="uuid1", refresh_data=True
        )
        # The tracking run read the inputs when it was created
        self.client.refresh_data.assert_not_called()

    def test_arguments_are_the_run_inputs(self):
        # `.remote()` values arrive verbatim: no rendering, no evaluation
        self.client.run_data.inputs = {
            "data": {"id": "123"},
            "other": "{{ globals.run_outputs_path }}",
        }
        run_worker("fnpkg.jobs:echo")
        assert self._published()[0]["result"] == {
            "data": {"id": "123"},
            "other": "{{ globals.run_outputs_path }}",
        }

    def _as_root(self, meta_info=None):
        self.client.run_data.pipeline = None
        self.client.run_data.meta_info = meta_info

    def test_a_root_sets_its_childrens_concurrency(self):
        self._as_root()
        run_worker("fnpkg.jobs:add")
        self.client.log_meta.assert_not_called()
        run_worker("fnpkg.jobs:fan")
        self.client.log_meta.assert_called_once_with(async_req=False, concurrency=2)

    def test_a_retry_keeps_the_concurrency_it_has(self):
        # Its first attempt's, or a live change
        self._as_root({"concurrency": 5})
        run_worker("fnpkg.jobs:fan")
        self.client.log_meta.assert_not_called()

    def test_a_child_sets_no_concurrency(self):
        # Only a top-level run owns children
        self._as_root()
        self.client.run_data.pipeline = mock.MagicMock(uuid="owner1")
        run_worker("fnpkg.jobs:fan")
        self.client.log_meta.assert_not_called()

    def test_script_ref(self):
        run_worker("scripts/run.py:double")
        assert self._published()[0]["result"] == 2

    def test_no_bytecode_next_to_the_code(self):
        run_worker("fnpkg.jobs:add")
        run_worker("scripts/run.py:double")
        assert [d for d, _, _ in os.walk(".") if "__pycache__" in d] == []
        assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"

    def test_exception_propagates_without_publishing(self):
        # Errors reach the logs and status through `fn worker`, never outputs.
        with pytest.raises(ValueError, match="bad input"):
            run_worker("fnpkg.jobs:boom")
        self.client.log_outputs.assert_not_called()

    def test_async_functions(self):
        self.client.run_data.inputs = {"x": 2}
        for name in ("fetch", "plain_fetch"):
            self.client.log_outputs.reset_mock()
            run_worker("fnpkg.jobs:" + name)
            assert self._published() == [{"async_req": False, "result": 4}]
        self.client.log_outputs.reset_mock()
        self.client.run_data.inputs = {"x": -1}
        with pytest.raises(ValueError, match="negative"):
            run_worker("fnpkg.jobs:fetch")
        self.client.log_outputs.assert_not_called()

    def test_success_publication_failure_raises(self):
        self.client.log_outputs.side_effect = ApiException(status=500)
        with pytest.raises(ApiException):
            run_worker("fnpkg.jobs:add")

    def test_non_json_results(self):
        with pytest.raises(SerializationError, match="isn't JSON-portable"):
            run_worker("fnpkg.jobs:returns_set")
        self.client.log_outputs.assert_not_called()

    def test_result_inline_limit(self):
        at_limit = "x" * (INLINE_LIMIT - 2)
        assert encode_result(at_limit) == at_limit
        with pytest.raises(SerializationError, match="1 MiB inline limit"):
            encode_result(at_limit + "x")

    def _declare_result(self, **io):
        io = dict(name="result", isOptional=True, **io)
        self.client.run_data.content = json.dumps({"outputs": [io]})

    def test_result_must_fit_its_declared_type(self):
        # The submitted declaration wins over the image's `-> str`; a key from a
        # newer platform is ignored
        for io, expected in [
            ({"type": "int"}, "expected `int`, got `str`"),
            ({"type": "int", "newKey": True}, "expected `int`, got `str`"),
            (
                {"type": "str", "validation": {"options": ["a", "b"]}},
                r"expected `str` in \['a', 'b'\], got `str`",
            ),
        ]:
            self._declare_result(**io)
            with pytest.raises(SerializationError, match=expected):
                run_worker("fnpkg.jobs:stale_hint")
        self.client.log_outputs.assert_not_called()
        # Checked, not coerced: a value that parses is published as returned
        self._declare_result(type="int")
        run_worker("fnpkg.jobs:numeric_string")
        assert self._published()[0]["result"] == "5"

    def test_rejected_result_stays_out_of_the_error(self):
        self._declare_result(type="int")
        with pytest.raises(SerializationError) as e:
            run_worker("fnpkg.jobs:secret")
        assert "s3cr3t" not in str(e.value)
        assert e.value.__cause__ is None and e.value.__suppress_context__

    def test_unreadable_declaration_is_not_checked(self):
        # An older image can't read a newer `validation`: published unchecked
        self._declare_result(type="int", validation={"newKey": True})
        run_worker("fnpkg.jobs:stale_hint")
        assert self._published()[0]["result"] == "bad"

    def _run_folder(self):
        """The run's folder in the pod, which the sidecar uploads."""
        root = os.path.join(os.getcwd(), "store", "uuid1")
        os.makedirs(os.path.join(root, "outputs"))
        self.client.get_artifacts_path.return_value = root

        def get_outputs_path(path):
            path = os.path.join(root, "outputs", path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            return path

        self.client.get_outputs_path.side_effect = get_outputs_path
        self._declare_result(type="artifacts")
        return root

    def _save(self, path):
        self.client.reset_mock()
        self.client.run_data.inputs = {"path": path}
        run_worker("fnpkg.jobs:save")
        return self._published()[0]["result"]

    def test_an_artifact_is_copied_to_the_runs_outputs(self):
        outputs = os.path.join(self._run_folder(), "outputs", "result")
        _write_files(".", [("model.pt", "weights"), ("model/sub/a.txt", "a")])
        file, folder = V1ArtifactKind.FILE, V1ArtifactKind.DIR
        for path, stored, kind, key in [
            ("model.pt", "model.pt", file, "files"),
            ("model/", "model/sub/a.txt", folder, "dirs"),
        ]:
            name = os.path.basename(os.path.normpath(path))
            assert self._save(path) == {key: ["uuid1/outputs/result/" + name]}
            assert os.path.isfile(os.path.join(outputs, stored))
            self.client.log_artifact_ref.assert_called_once_with(
                path=os.path.join(outputs, name),
                kind=kind,
                name="result",
                rel_path="outputs/result/" + name,
            )

    def test_a_retried_artifact_replaces_the_first_attempts(self):
        outputs = os.path.join(self._run_folder(), "outputs", "result")
        _write_files(".", [("model/a.txt", "a"), ("model/b.txt", "b")])
        self._save("model")
        os.remove("model/b.txt")
        self._save("model")
        assert os.listdir(os.path.join(outputs, "model")) == ["a.txt"]

    def test_an_artifact_in_the_runs_folder_isnt_copied(self):
        # With `mount`, the function starts in `uploads/`
        root = self._run_folder()
        path = os.path.join(root, "uploads", "model.pt")
        _write_files(".", [(path, "weights")])
        assert self._save(path) == {"files": ["uuid1/uploads/model.pt"]}
        # The whole folder
        assert self._save(root) == {"dirs": ["uuid1"]}
        self.client.get_outputs_path.assert_not_called()

    def test_links_in_the_runs_folder(self):
        # The sidecar doesn't enter a linked folder
        uploads = os.path.join(self._run_folder(), "uploads")
        _write_files(uploads, [("ckpt-5/a.pt", "a"), ("blobs/9f3c", "b")])
        os.symlink("ckpt-5", os.path.join(uploads, "latest"))
        os.symlink("blobs/9f3c", os.path.join(uploads, "b.pt"))
        for path, result in [
            ("latest", {"dirs": ["uuid1/uploads/ckpt-5"]}),
            ("latest/a.pt", {"files": ["uuid1/uploads/ckpt-5/a.pt"]}),
            ("b.pt", {"files": ["uuid1/uploads/blobs/9f3c"]}),
        ]:
            assert self._save(os.path.join(uploads, path)) == result

    def test_an_artifact_that_cant_be_published(self):
        self._run_folder()
        with pytest.raises(SerializationError, match="`missing.pt` doesn't exist"):
            self._save("missing.pt")
        with pytest.raises(SerializationError, match="expected `artifacts`, got `str`"):
            run_worker("fnpkg.jobs:stale_hint")
        # Its readers couldn't tell the path from a plain dict
        self._declare_result(type="any")
        with pytest.raises(SerializationError, match="annotate it as an `Artifact`"):
            self._save("fnpkg")
        self.client.log_artifact_ref.assert_not_called()
        self.client.log_outputs.assert_not_called()

    def _declare_outputs(self, **ios):
        outputs = [dict(name=name, isOptional=True, **io) for name, io in ios.items()]
        self.client.run_data.content = json.dumps({"outputs": outputs})

    def test_named_outputs_are_published_together(self):
        outputs = os.path.join(self._run_folder(), "outputs")
        self._declare_outputs(loss={"type": "float"}, model={"type": "artifacts"})
        _write_files(".", [("model.pt", "weights")])
        self.client.run_data.inputs = {"path": "model.pt"}
        run_worker("fnpkg.jobs:fit")
        assert self._published() == [
            {
                "async_req": False,
                "loss": 0.5,
                "model": {"files": ["uuid1/outputs/model/model.pt"]},
            }
        ]
        self.client.log_artifact_ref.assert_called_once_with(
            path=os.path.join(outputs, "model", "model.pt"),
            kind=V1ArtifactKind.FILE,
            name="result__model",
            rel_path="outputs/model/model.pt",
        )

    def test_named_outputs_that_cant_be_published(self):
        half = "x" * (INLINE_LIMIT // 2)
        self.client.run_data.inputs = {"path": "model.pt", "text": half}
        # Stored together, so the limit is on their sum
        with pytest.raises(SerializationError, match="over the 1 MiB inline limit"):
            run_worker("fnpkg.jobs:pair")
        # Each declaration is read alone: `model`'s newer key leaves `loss` checked
        self._declare_outputs(
            loss={"type": "int"},
            model={"type": "artifacts", "validation": {"newKey": True}},
        )
        with pytest.raises(SerializationError, match="`loss`: expected `int`"):
            run_worker("fnpkg.jobs:fit")
        # An image older or newer than the submitted declaration
        self._declare_outputs(loss={"type": "float"}, model={"type": "artifacts"})
        with pytest.raises(
            SerializationError, match="Expected fields `loss`, `model`, got `str`"
        ):
            run_worker("fnpkg.jobs:stale_hint")
        self._declare_result(type="any")
        with pytest.raises(
            SerializationError, match="Expected fields `result`, got `Scores`"
        ):
            run_worker("fnpkg.jobs:fit")
        self.client.log_outputs.assert_not_called()

    def test_a_class_with_one_result_field(self):
        # It declares what `-> int` does
        self._declare_outputs(result={"type": "int"})
        run_worker("fnpkg.jobs:respond")
        assert self._published() == [{"async_req": False, "result": 7}]

    def _downloads(self, *paths):
        """What the init containers left for the function."""
        root = os.path.join(os.getcwd(), "artifacts")
        patcher = mock.patch.object(ctx_paths, "CONTEXT_MOUNT_ARTIFACTS", root)
        patcher.start()
        self.addCleanup(patcher.stop)
        _write_files(root, [(path, "weights") for path in paths])
        return root

    def test_artifact_arguments(self):
        root = self._downloads("up1/outputs/model.pt", "my/model.pt")
        # A folder that a run returned empty
        os.makedirs(os.path.join(root, "up2/outputs/model"))
        file = {"files": ["up1/outputs/model.pt"]}
        folder = {"dirs": ["up2/outputs/model"]}
        # From YAML: `[from, to]`
        moved = {"files": [["up3/outputs/model.pt", "my/model.pt"]]}
        for inputs, base in [
            ({"model": file}, None),
            ({"model": file, "base": None}, None),
            ({"model": file, "base": folder}, root + "/up2/outputs/model"),
            ({"model": file, "base": moved}, root + "/my/model.pt"),
        ]:
            self.client.log_outputs.reset_mock()
            self.client.run_data.inputs = inputs
            run_worker("fnpkg.jobs:read")
            assert self._published()[0]["result"] == {
                "path": root + "/up1/outputs/model.pt",
                "base": base,
            }

    def test_artifact_lists(self):
        root = self._downloads("up1/a.pt", "up2/a.pt", "up3/model/a.txt")
        files = ["up2/a.pt", "up1/a.pt"]
        for value, paths in [
            ({"files": files}, files),
            ({"files": files[:1]}, files[:1]),
            # Files first, then folders
            ({"dirs": ["up3/model"], "files": files}, files + ["up3/model"]),
        ]:
            self.client.log_outputs.reset_mock()
            self.client.run_data.inputs = {"models": value}
            run_worker("fnpkg.jobs:read_all")
            expected = [os.path.join(root, path) for path in paths]
            assert self._published()[0]["result"] == expected
        # Each one knows where it's stored
        self._declare_result(type="artifacts")
        self.client.log_outputs.reset_mock()
        run_worker("fnpkg.jobs:forward_last")
        assert self._published()[0]["result"] == {"dirs": ["up3/model"]}
        self.client.run_data.inputs = {"models": {"files": ["up1/a.pt", "up4/a.pt"]}}
        with pytest.raises(ArgumentError, match="run `up4` has no files at `a.pt`"):
            run_worker("fnpkg.jobs:read_all")

    def test_a_returned_argument_stays_where_its_stored(self):
        self._downloads("up1/outputs/model.pt", "my/model.pt")
        self._declare_result(type="artifacts")
        # `[from, to]` only sets where it landed
        for stored in ["up1/outputs/model.pt", ["up1/outputs/model.pt", "my/model.pt"]]:
            self.client.log_outputs.reset_mock()
            self.client.run_data.inputs = {"model": {"files": [stored]}}
            run_worker("fnpkg.jobs:forward")
            result = self._published()[0]["result"]
            assert result == {"files": ["up1/outputs/model.pt"]}
        self.client.get_outputs_path.assert_not_called()
        self.client.log_artifact_ref.assert_not_called()

    def test_artifact_arguments_that_cant_be_read(self):
        self._downloads()
        for value, message in [
            ({"files": ["up1/outputs/a.pt"]}, "run `up1` has no files at `outputs/a"),
            ({"files": [["up1/b.pt", "my/b.pt"]]}, "run `up1` has no files at `b.pt`"),
            ({"files": ["up1/a.pt", "up1/b.pt"]}, "takes one file or folder"),
            ("up1/a.pt", "takes one file or folder"),
        ]:
            self.client.run_data.inputs = {"model": value}
            with pytest.raises(ArgumentError, match=message):
                run_worker("fnpkg.jobs:read")
        self.client.log_outputs.assert_not_called()

    def test_top_level_remote_is_blocked(self):
        with mock.patch("polyaxon._functions.runs.RunClient") as remote_client:
            with pytest.raises(DefinitionError, match="__main__"):
                run_worker("fnpkg.toplevel:add")
        remote_client.assert_not_called()
        self.client.log_outputs.assert_not_called()

    def test_offline_and_no_op_fail_before_running(self):
        for key in ("is_offline", "no_op"):
            with mock.patch.object(settings.CLIENT_CONFIG, key, True):
                with pytest.raises(PolyaxonContainerException, match="NO_OP"):
                    run_worker("fnpkg.jobs:add")
        self.init.assert_not_called()

    def test_input_read_errors(self):
        for status in (401, 403):
            self.init.side_effect = ApiException(status=status)
            with pytest.raises(PolyaxonContainerException) as e:
                run_worker("fnpkg.jobs:add")
            assert str(e.value) == AUTH_ERROR
        self.init.side_effect = ApiException(status=500)
        with pytest.raises(ApiException):
            run_worker("fnpkg.jobs:add")
        self.client.log_outputs.assert_not_called()


@pytest.mark.functions_mark
class TestWorkerCommand(BaseTestCase):
    def test_exit_codes(self):
        runner = CliRunner()
        with mock.patch("polyaxon._functions.worker.run_worker") as run:
            result = runner.invoke(fn, ["worker", "--ref", "m:f"])
            assert result.exit_code == 0, result.output
            run.assert_called_once_with("m:f")

            run.side_effect = ValueError("bad input")
            result = runner.invoke(fn, ["worker", "--ref", "m:f"])
            assert result.exit_code == 1

    def test_function_exit_is_a_failure(self):
        # The function returned nothing, so the run must not succeed.
        for code in (0, None, 3):
            with mock.patch("polyaxon._functions.worker.run_worker") as run:
                run.side_effect = SystemExit(code)
                result = CliRunner().invoke(fn, ["worker", "--ref", "m:f"])
            assert result.exit_code == 1

    def test_registered_and_hidden(self):
        from polyaxon.cli import cli

        assert cli.commands["fn"].hidden is True


@pytest.mark.functions_mark
class TestTerminationMessage(BaseTestCase):
    def _termination_log(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        log = os.path.join(directory, "termination-log")
        open(log, "w").close()  # Kubernetes mounts the file before the container starts
        patcher = mock.patch("polyaxon._functions.worker.TERMINATION_LOG", log)
        patcher.start()
        self.addCleanup(patcher.stop)
        return log

    def test_failure_writes_termination_message(self):
        for error, message in [
            (ValueError("bad input"), "ValueError: bad input"),
            # From an `async def`; not an `Exception`
            (asyncio.CancelledError("gave up"), "CancelledError: gave up"),
        ]:
            log = self._termination_log()
            with mock.patch("polyaxon._functions.worker.run_worker") as run:
                run.side_effect = error
                result = CliRunner().invoke(fn, ["worker", "--ref", "m:f"])
            assert result.exit_code == 1
            with open(log) as f:
                assert f.read() == message

    def test_truncated_to_limit(self):
        log = self._termination_log()
        write_termination_message(ValueError("x" * 5000))
        with open(log) as f:
            assert len(f.read()) == TERMINATION_LIMIT

    def test_skipped_outside_kubernetes(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        log = os.path.join(directory, "termination-log")
        with mock.patch("polyaxon._functions.worker.TERMINATION_LOG", log):
            write_termination_message(ValueError("bad input"))
        assert not os.path.exists(log)
