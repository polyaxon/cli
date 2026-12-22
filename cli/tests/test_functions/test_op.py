import asyncio
from datetime import datetime, timedelta
import os
import pytest
import tempfile
from types import SimpleNamespace
from typing import Any, List, Literal, NamedTuple, Optional
from unittest import mock

from polyaxon import settings
from polyaxon._functions.op import SCRIPT_MODULE, WORKER_COMMAND, get_ref
from polyaxon._functions.types import INLINE_LIMIT
from polyaxon._polyaxonfile import (
    CompiledOperationSpecification,
    OperationSpecification,
)
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.functions import (
    ArgumentError,
    Artifact,
    AsyncInvocation,
    DefinitionError,
    Invocation,
    InvocationFailed,
    Op,
    Operation,
    op,
)
from polyaxon.k8s import V1Container
from polyaxon.schemas import (
    V1CronSchedule,
    V1DateTimeSchedule,
    V1IntervalSchedule,
    V1Mount,
    V1Plugins,
    V1StatusCondition,
    V1Statuses,
    V1Termination,
)
from tests.test_functions.utils import CODE_MOUNT, CODE_ROOT


def _invocation(status=V1Statuses.SUCCEEDED, result=3, component=None):
    client = mock.MagicMock(run_uuid="uuid1")
    condition = V1StatusCondition.get_condition(type=status, status="True")
    client.get_statuses.return_value = (status, [condition])
    client.run_data = SimpleNamespace(outputs={"result": result})
    return Invocation(client, component or train.component)


@op(
    image="registry/train:1.2",
    resources={"cpu": "2"},
    queue="gpu",
    termination=V1Termination(max_retries=2, timeout=3600),
)
def train(data: str, lr: float = 0.01, epochs: int = 3) -> dict:
    return {"data": data, "lr": lr, "epochs": epochs}


@op
def bare(x):
    return x


@op(image="img")
def typed(
    flag: bool,
    name: str,
    mode: Literal["fast", "slow"] = "fast",
    tag: Optional[str] = None,
    extra: Any = None,
    timeout: int = 10,
) -> None:
    pass


def plain(x: int) -> int:
    return x


def save() -> Artifact:
    return Artifact("model.pt")


@op(image="img")
def score(model: Artifact, base: Artifact = None, note: Any = None) -> float:
    return 1.0


@op(image="img")
def compare(models: List[Artifact]) -> float:
    return 1.0


STORED = {"files": ["uuid1/outputs/result/model.pt"]}
FOLDER = {"dirs": ["uuid2/outputs/result/model"]}


def _artifact():
    artifact = Artifact("/plx-context/artifacts/uuid1/outputs/result/model.pt")
    artifact._stored = STORED
    return artifact


def _get_downloads(operation):
    """The artifacts that the compiled run's init containers download."""
    compiled = OperationSpecification.compile_operation(operation)
    compiled.apply_params(operation.params)
    compiled = CompiledOperationSpecification.apply_operation_contexts(compiled)
    compiled = CompiledOperationSpecification.apply_run_connections_params(compiled)
    return [init.artifacts.to_dict() for init in compiled.run.init or []]


def with_args(*args):
    pass


def with_kwargs(**kwargs):
    pass


def positional_only(x, /):
    pass


async def fetch(x: int) -> int:
    return x * 2


def generator():
    yield 1


async def async_generator():
    yield 1


class Model:
    def method(self):
        pass


def with_reserved_name(globals: str):
    pass


def with_result_param(result: str) -> int:
    pass


def with_bad_default(x: Any = object()):
    pass


class Scores(NamedTuple):
    loss: float
    model: Artifact


@op(image="img")
def fit(lr: float) -> Scores:
    return Scores(lr, Artifact("model.pt"))


def with_output_param(model: str) -> Scores:
    pass


class Response(NamedTuple):
    result: int


@op(image="img")
def respond() -> Response:
    return Response(7)


@pytest.mark.functions_mark
class TestOpDefinition(BaseTestCase):
    def test_component(self):
        assert isinstance(train, Op)
        ref = "{}:train".format(__name__)
        assert train.ref == ref
        component = train.component.to_dict()
        assert component["name"] == "train"
        assert component["inputs"] == [
            {"name": "data", "type": "str"},
            {
                "name": "lr",
                "type": "float",
                "value": 0.01,
                "isOptional": True,
                "verbatim": True,
            },
            {
                "name": "epochs",
                "type": "int",
                "value": 3,
                "isOptional": True,
                "verbatim": True,
            },
        ]
        assert component["outputs"] == [
            {"name": "result", "type": "dict", "isOptional": True}
        ]
        assert component["container"] == {
            "image": "registry/train:1.2",
            "command": WORKER_COMMAND,
            "args": ["--ref", ref],
        }
        assert component["resources"] == {"cpu": "2"}
        assert component["queue"] == "gpu"
        assert component["termination"] == {"maxRetries": 2, "timeout": 3600}

    def test_named_outputs(self):
        assert [io.to_dict() for io in fit.component.outputs] == [
            {"name": "loss", "type": "float", "isOptional": True},
            {"name": "model", "type": "artifacts", "isOptional": True},
        ]
        with pytest.raises(DefinitionError, match="plugins.collect_artifacts"):
            op(fit.fn, image="img", plugins={"collectArtifacts": False})

    def test_bare_decorator(self):
        assert isinstance(bare, Op)
        assert bare.component.inputs[0].type == "any"
        assert bare.component.outputs[0].type == "any"
        assert bare.component.container.image is None

    def test_local_call_and_wrapping(self):
        # Without NO_OP, a local call is a run
        with mock.patch.object(settings.CLIENT_CONFIG, "no_op", True):
            result = train("s3://x", epochs=5)
        assert result == {"data": "s3://x", "lr": 0.01, "epochs": 5}
        assert train.__name__ == "train"
        assert train.__wrapped__ is train.fn

    def test_async_function(self):
        fetched = op(fetch, image="img")
        component = fetched.component.to_dict()
        assert component["inputs"] == [{"name": "x", "type": "int"}]
        assert [o["type"] for o in component["outputs"]] == ["int"]
        with mock.patch.object(settings.CLIENT_CONFIG, "no_op", True):
            assert asyncio.run(fetched(2)) == 4

    def test_component_is_a_copy(self):
        train.component.name = "changed"
        assert train.component.name == "train"

    def test_container_fields(self):
        as_dict = op(plain, container={"image": "img", "imagePullPolicy": "Always"})
        assert as_dict.component.container.image_pull_policy == "Always"
        assert as_dict.component.container.command == WORKER_COMMAND

        container = V1Container(image="img", working_dir="/code")
        as_model = op(plain, container=container)
        assert as_model.component.container.working_dir == "/code"
        assert as_model.component.container.args == ["--ref", as_model.ref]
        assert container.command is None

    def test_rejected_fields(self):
        for fields, message in [
            ({"cmd": "python x.py"}, "sets cmd itself"),
            ({"inputs": []}, "sets inputs itself"),
            ({"kind": "component"}, "sets kind itself"),
            ({"run": {"kind": "job"}}, "sets run itself"),
            ({"run_patch": {"cmd": "true"}}, "sets run_patch itself"),
            ({"runPatch": {"cmd": "true"}}, "sets run_patch itself"),
            ({"params": {"a": {"value": 1}}}, "sets params itself"),
            ({"hub_ref": "other"}, "sets hub_ref itself"),
            ({"pathRef": "other.yaml"}, "sets path_ref itself"),
            ({"schedule": {"kind": "cron"}}, "Invalid `@op` fields"),
            ({"matrix": {"kind": "grid", "params": {}}}, "support matrix"),
            (
                {"mount": [CODE_MOUNT], "plugins": {"collectArtifacts": False}},
                "plugins.collect_artifacts",
            ),
            (
                {"mount": [CODE_MOUNT], "plugins": V1Plugins(auto_resume=False)},
                "plugins.auto_resume",
            ),
            # Checked after conversion: the string turns into False.
            (
                {"mount": [CODE_MOUNT], "plugins": {"autoResume": "false"}},
                "plugins.auto_resume",
            ),
            ({"mount": [CODE_MOUNT], "plugins": {"autoResume": "x"}}, "plugins"),
            ({"mount": "./src"}, "takes a list"),
            ({"mount": [1]}, "Invalid mount"),
            ({"upload": "false"}, "`upload` takes a bool"),
            ({"upload": True, "mount": "./src"}, "takes a list"),
            ({"mount": ["{}:code".format(__file__)]}, "must be a folder"),
            ({"mount": ["{}:code".format(CODE_ROOT + "-missing")]}, "must be a folder"),
            ({"mount": [os.path.dirname(__file__)]}, "can't be imported"),
            (
                {"mount": [CODE_MOUNT], "container": {"workingDir": "/app"}},
                "container.workingDir",
            ),
            ({"ports": [8000]}, "make a service"),
            ({"service": {"ports": [8000]}}, "make a service"),
            ({"plugins": {"sandbox": True}}, "plugins.sandbox"),
            ({"plugins": V1Plugins(sandbox=True)}, "plugins.sandbox"),
            ({"plugins": {"ssh": True}}, "plugins.ssh"),
            ({"plugins": V1Plugins(ssh=True)}, "plugins.ssh"),
            ({"container": {"image": "i", "command": ["sh"]}}, "container.command"),
            ({"container": V1Container(image="i", args=["x"])}, "container.command"),
            ({"image": "a", "container": {"image": "b"}}, "not both"),
            ({"bogus": 1}, "Invalid `@op` fields"),
            ({"pipeline": {"concurrency": 2}}, "Invalid `@op` fields"),
            ({"concurrency": 0}, "`concurrency` takes a positive int"),
            ({"concurrency": True}, "`concurrency` takes a positive int"),
            ({"concurrency": "2"}, "`concurrency` takes a positive int"),
        ]:
            with pytest.raises(DefinitionError, match=message):
                op(plain, **fields)

    def test_returning_an_artifact_needs_the_runs_files_stored(self):
        for plugins in (
            {"collectArtifacts": False},
            V1Plugins(collect_artifacts=False),
        ):
            assert op(plain, plugins=plugins).component.plugins
            with pytest.raises(DefinitionError, match="plugins.collect_artifacts"):
                op(save, plugins=plugins)
        for plugins in (None, {"collectArtifacts": True}, {"collectLogs": False}):
            assert op(save, plugins=plugins).component.outputs[0].type == "artifacts"

    def test_artifact_arguments(self):
        operation = score.bind(_artifact()).operation
        assert operation.params["model"].to_dict() == {
            "value": STORED,
            "verbatim": True,
        }
        # Nothing to download for `base`, which is omitted
        assert _get_downloads(operation) == [STORED]
        assert _get_downloads(score.bind(_artifact(), _artifact()).operation) == [
            STORED,
            STORED,
        ]
        # The server fills it from the run that returned it
        saved = _invocation(result=STORED, component=op(save, image="img").component)
        operation = score.bind(saved).operation
        assert operation.params["model"].to_dict() == {
            "ref": "runs.uuid1",
            "value": "outputs.result",
            "verbatim": True,
        }

    def test_map_over_artifacts(self):
        with (
            mock.patch.object(Operation, "submit", autospec=True) as submit,
            mock.patch("polyaxon._functions.op.get_results"),
        ):
            score.map([_artifact(), FOLDER])
        (operation,) = submit.call_args.args
        assert [values["model"] for values in operation.operation.matrix.values] == [
            STORED,
            FOLDER,
        ]

    def test_artifact_lists(self):
        other = {"files": ["uuid3/outputs/result/model.pt"]}
        saved = _invocation(result=STORED, component=op(save, image="img").component)
        for models, value in [
            ([_artifact()], STORED),
            # Artifacts, and the results of remote calls
            ((other, _artifact()), {"files": other["files"] + STORED["files"]}),
            (
                [FOLDER, _artifact(), other],
                {**FOLDER, "files": [*STORED["files"], *other["files"]]},
            ),
            # One run's result is a list of one
            (saved, STORED),
        ]:
            operation = compare.bind(models).operation
            if isinstance(models, Invocation):
                assert operation.params["models"].ref == "runs.uuid1"
            else:
                assert operation.params["models"].value == value
                assert _get_downloads(operation) == [value]

    def test_rejected_artifact_lists(self):
        for models, message in [
            # It would download the whole store
            ([], "at least one artifact"),
            ([{}], "at least one artifact"),
            ([Artifact("a.pt")], "no run stored `a.pt`"),
            (["a.pt"], "a.pt"),
            ([[_artifact()]], "models"),
        ]:
            with pytest.raises(ArgumentError, match=message) as e:
                compare.bind(models)
            assert e.value.param == "models"
        # A list for a single artifact
        with pytest.raises(ArgumentError, match="model"):
            score.bind([_artifact()])

    def test_rejected_artifact_arguments(self):
        for submit, param, message in [
            (lambda: score.bind(Artifact("a.pt")), "model", "no run stored `a.pt`"),
            (lambda: score.bind("a.pt"), "model", "a.pt"),
            (lambda: score.bind(_invocation(result="a.pt")), "model", "a.pt"),
            (lambda: score.bind(_artifact(), note=_artifact()), "note", "annotate"),
            (lambda: score.bind(_artifact(), note=[_artifact()]), "note", "portable"),
        ]:
            with pytest.raises(ArgumentError, match=message) as e:
                submit()
            assert e.value.param == param

    def test_schedule(self):
        for schedule in (
            V1CronSchedule(cron="0 0 * * *"),
            V1IntervalSchedule(frequency=timedelta(hours=1)),
            V1DateTimeSchedule(start_at=datetime(2030, 1, 1)),
        ):
            for value in (schedule, schedule.to_dict()):
                scheduled = op(plain, schedule=value)
                assert scheduled.component.schedule.to_dict() == schedule.to_dict()

    def test_concurrency(self):
        fan = op(plain, concurrency=4)
        assert fan.concurrency == 4
        # Kept on the op, not in the component
        assert fan.component.to_dict() == op(plain).component.to_dict()
        assert bare.concurrency is None

    def test_mount(self):
        ref = "{}:plain".format(__name__)
        for mount in [
            [CODE_MOUNT, "./data:data"],
            [V1Mount(path_from=CODE_ROOT, path_to="code")],
            [{"from": CODE_ROOT, "to": "code"}],
            # Without a destination, the upload lands in the run's root
            [CODE_ROOT],
        ]:
            mounted = op(plain, mount=mount)
            assert mounted.ref == ref
            resolved = mounted.component.get_resolved_mount()
            assert resolved[0].path_from == CODE_ROOT

        # The worker starts in the first mount
        for mount, working_dir in [
            ([CODE_MOUNT, "./data:data"], "{{ globals.run_artifacts_path }}/code"),
            (
                ["{}:/workspace/src".format(CODE_ROOT)],
                "{{ globals.run_artifacts_path }}/workspace/src",
            ),
            ([CODE_ROOT], "{{ globals.run_artifacts_path }}"),
        ]:
            container = op(plain, mount=mount).component.container
            assert container.working_dir == working_dir
        assert op(plain).component.container.working_dir is None

        # In the worker's pod, the mount is the working directory
        with mock.patch.object(settings.CLIENT_CONFIG, "is_managed", True):
            assert op(plain, mount=["./missing:code"]).ref == ref

    def test_build_with_mount(self):
        # The upload goes to the builder; the job runs in the built image
        build = {"hubRef": "kaniko", "connection": "registry"}
        mounted = op(plain, mount=[CODE_MOUNT], build=build)
        assert mounted.ref == "{}:plain".format(__name__)
        assert mounted.component.build.hub_ref == "kaniko"
        assert mounted.component.container.working_dir is None
        # The image sets its working directory, and the pod needs no upload plugins
        mounted = op(
            plain,
            mount=[CODE_MOUNT],
            build=build,
            container={"workingDir": "/app"},
            plugins={"autoResume": False},
        )
        assert mounted.component.container.working_dir == "/app"
        # The builder gets the code root: the ref must resolve from it
        with pytest.raises(DefinitionError, match="mount the folder that contains"):
            op(plain, mount=[os.path.dirname(__file__)], build=build)

    def test_upload(self):
        # `upload=True` uploads the folder Python starts in
        cwd = os.getcwd()
        os.chdir(CODE_ROOT)
        self.addCleanup(os.chdir, cwd)
        uploaded = op(plain, upload=True)
        assert uploaded.ref == "{}:plain".format(__name__)
        assert uploaded.component.mount == [".:uploads"]
        assert (
            uploaded.component.container.working_dir
            == "{{ globals.run_artifacts_path }}/uploads"
        )
        # Before the mounts, as the code root
        with_data = op(plain, upload=True, mount=["../datasets:data"])
        assert with_data.component.mount == [".:uploads", "../datasets:data"]
        assert op(plain, upload=False).component.mount is None

    def test_rejected_targets(self):
        def nested():
            pass

        for target, message in [
            (lambda: None, "module-level function"),
            (nested, "module-level function"),
            (Model.method, "module-level function"),
            (Model, "class makes a service"),
            (len, "takes a function"),
            (generator, "generator functions"),
            (async_generator, "generator functions"),
            (with_args, r"\*args"),
            (with_kwargs, r"\*\*kwargs"),
            (positional_only, "positional-only"),
            (with_reserved_name, "Invalid input/output `globals`"),
            (with_result_param, "`result` is the output's name"),
            (with_output_param, "`model` is the output's name"),
            (with_bad_default, "Invalid default"),
        ]:
            with pytest.raises(DefinitionError, match=message):
                op(target)


@pytest.mark.functions_mark
class TestGetRef(BaseTestCase):
    def _fn(self):
        return SimpleNamespace(__module__="__main__", __qualname__="train")

    def test_module_function(self):
        assert get_ref(plain) == "{}:plain".format(__name__)

    def test_script(self):
        script = os.path.join(os.getcwd(), "pipelines", "train.py")
        with mock.patch.dict(
            "sys.modules", {"__main__": SimpleNamespace(__file__=script)}
        ):
            assert get_ref(self._fn()) == "pipelines/train.py:train"

    def test_script_loaded_by_the_worker(self):
        # A nested op in a script the worker loaded keeps the script's ref.
        script = os.path.join(os.getcwd(), "pipelines", "train.py")
        module = SimpleNamespace(__file__=script, __spec__=SimpleNamespace(name="x"))
        fn = SimpleNamespace(__module__=SCRIPT_MODULE, __qualname__="inner")
        with mock.patch.dict("sys.modules", {SCRIPT_MODULE: module}):
            assert get_ref(fn) == "pipelines/train.py:inner"

    def test_module_launched_with_dash_m(self):
        spec = SimpleNamespace(name="pkg.flow")
        main = SimpleNamespace(__file__="/x/flow.py", __spec__=spec)
        with mock.patch.dict("sys.modules", {"__main__": main}):
            assert get_ref(self._fn()) == "pkg.flow:train"

    def test_main_module_in_a_spawned_process(self):
        # `spawn` and `forkserver` import the main module again as `__mp_main__`
        fn = SimpleNamespace(__module__="__mp_main__", __qualname__="train")
        script = SimpleNamespace(
            __file__=os.path.join(os.getcwd(), "pipelines", "train.py"), __spec__=None
        )
        module = SimpleNamespace(
            __file__=os.path.join(os.getcwd(), "pkg", "flow.py"),
            __spec__=SimpleNamespace(name="pkg.flow"),
        )
        # `upload=True` mounts `.`
        for root in (None, "."):
            with mock.patch.dict("sys.modules", {"__mp_main__": script}):
                assert get_ref(fn, root) == "pipelines/train.py:train"
            with mock.patch.dict("sys.modules", {"__mp_main__": module}):
                assert get_ref(fn, root) == "pkg.flow:train"

    def test_script_outside_working_directory(self):
        script = os.path.join(os.path.dirname(os.getcwd()), "train.py")
        with mock.patch.dict(
            "sys.modules", {"__main__": SimpleNamespace(__file__=script)}
        ):
            with pytest.raises(DefinitionError, match="under the working directory"):
                get_ref(self._fn())

    def test_mounted_module(self):
        assert get_ref(plain, CODE_ROOT) == "{}:plain".format(__name__)
        root = os.path.dirname(__file__)
        with pytest.raises(DefinitionError, match="mount the folder that contains"):
            get_ref(plain, root)

    def test_mounted_script(self):
        root = os.path.join(os.getcwd(), "src")
        script = os.path.join(root, "flows", "train.py")
        with mock.patch.dict(
            "sys.modules", {"__main__": SimpleNamespace(__file__=script)}
        ):
            assert get_ref(self._fn(), root) == "flows/train.py:train"
            with pytest.raises(DefinitionError, match="under the mounted"):
                get_ref(self._fn(), os.path.join(root, "other"))

    def test_mounted_code_through_a_symlink(self):
        # `sys.path` names the code through a link; the mount names the real folder
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(os.path.realpath(tmp), "code")
            os.makedirs(os.path.join(root, "pkg"))
            link = os.path.join(tmp, "link")
            os.symlink(root, link)
            module = SimpleNamespace(__file__=os.path.join(link, "pkg", "flow.py"))
            script = SimpleNamespace(__file__=os.path.join(link, "flows", "train.py"))
            fn = SimpleNamespace(__module__="pkg.flow", __qualname__="train")
            modules = {"pkg.flow": module, "__main__": script}
            with mock.patch.dict("sys.modules", modules):
                assert get_ref(fn, root) == "pkg.flow:train"
                assert get_ref(self._fn(), root) == "flows/train.py:train"

    def test_mounted_code_under_symlinks(self):
        # The ref keeps the link names the upload keeps, if its mode uploads them
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            root = os.path.join(tmp, "app")
            os.makedirs(os.path.join(root, "real"))
            os.makedirs(os.path.join(tmp, "libs", "shared"))
            # One link to a folder outside the mount, one to a folder inside it
            os.symlink(
                os.path.join(tmp, "libs", "shared"), os.path.join(root, "shared")
            )
            os.symlink(os.path.join(root, "real"), os.path.join(root, "inner"))
            module = SimpleNamespace(__file__=os.path.join(root, "shared", "jobs.py"))
            script = SimpleNamespace(__file__=os.path.join(root, "inner", "run.py"))
            fn = SimpleNamespace(__module__="shared.jobs", __qualname__="train")
            modules = {"shared.jobs": module, "__main__": script}
            with mock.patch.dict("sys.modules", modules):
                for mode in (None, "skip", "error"):
                    with pytest.raises(DefinitionError, match="use `resolve-all`"):
                        get_ref(fn, root, mode)
                    with pytest.raises(DefinitionError, match="use `resolve-safe`"):
                        get_ref(self._fn(), root, mode)
                with pytest.raises(DefinitionError, match="mode `resolve-safe`"):
                    get_ref(fn, root, "resolve-safe")
                assert get_ref(self._fn(), root, "resolve-safe") == "inner/run.py:train"
                assert get_ref(fn, root, "resolve-all") == "shared.jobs:train"
                assert get_ref(self._fn(), root, "resolve-all") == "inner/run.py:train"
                # `@op` checks with its own mode
                mount = ["{}:code".format(root)]
                with mock.patch.object(plain, "__module__", "shared.jobs"):
                    with pytest.raises(DefinitionError, match="mode `skip`"):
                        op(plain, mount=mount)
                    shared = op(plain, mount=mount, symlink_mode="resolve-all")
                    aliased = op(plain, mount=mount, symlinkMode="resolve-all")
                assert shared.ref == aliased.ref == "shared.jobs:plain"
                assert shared.component.symlink_mode == "resolve-all"

    def test_script_through_a_symlink(self):
        # `run.py -> scripts/train.py`: without a mount the image holds the file
        # the link points to; a mount's upload keeps the link's name
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            os.makedirs(os.path.join(tmp, "scripts"))
            target = os.path.join(tmp, "scripts", "train.py")
            open(target, "w").close()
            os.symlink(target, os.path.join(tmp, "run.py"))
            self.addCleanup(os.chdir, os.getcwd())
            os.chdir(tmp)
            script = SimpleNamespace(__file__=os.path.join(tmp, "run.py"))
            with mock.patch.dict("sys.modules", {"__main__": script}):
                assert get_ref(self._fn()) == "scripts/train.py:train"
                assert get_ref(self._fn(), tmp, "resolve-safe") == "run.py:train"
                with pytest.raises(DefinitionError, match="mode `skip`"):
                    get_ref(self._fn(), tmp)

    def test_interactive_session(self):
        with mock.patch.dict("sys.modules", {"__main__": SimpleNamespace()}):
            with pytest.raises(DefinitionError, match="interactive session"):
                get_ref(self._fn())


@pytest.mark.functions_mark
class TestBind(BaseTestCase):
    def test_bind_returns_operation(self):
        operation = train.bind("s3://x", epochs=5)
        assert isinstance(operation, Operation)
        v1 = operation.operation
        assert v1.params["data"].value == "s3://x"
        assert v1.params["lr"].value == 0.01
        assert v1.params["epochs"].value == 5
        # Passed as written: never rendered or evaluated
        assert all(p.verbatim is True for p in v1.params.values())
        assert v1.component.to_dict() == train.component.to_dict()

    def test_operation_is_a_copy(self):
        operation = train.bind("s3://x")
        operation.operation.params["data"].value = "changed"
        assert operation.operation.params["data"].value == "s3://x"

    def test_function_param_named_timeout(self):
        v1 = typed.bind(True, "n", timeout=30).operation
        assert v1.params["timeout"].value == 30

    def test_values_follow_platform_validation(self):
        v1 = typed.bind("false", 3).operation
        assert v1.params["flag"].value is False
        assert v1.params["name"].value == "3"
        assert typed.bind(True, "003").operation.params["name"].value == "003"

    def test_none(self):
        v1 = typed.bind(True, "n", tag=None, extra=None).operation
        assert v1.params["tag"].value is None
        assert v1.params["extra"].value is None
        with pytest.raises(ArgumentError, match="replaces `None`") as e:
            train.bind("s3://x", lr=None)
        assert e.value.param == "lr"

    def test_invocation_argument_is_a_data_edge(self):
        for result in (5, 0, None):
            with self.subTest(result=result):
                v1 = typed.bind(True, "n", extra=_invocation(result=result)).operation
                assert v1.params["extra"].to_dict() == {
                    "ref": "runs.uuid1",
                    "value": "outputs.result",
                    "verbatim": True,
                }
        # The run's value is validated like a plain one
        with pytest.raises(ArgumentError) as e:
            train.bind("s3://x", epochs=_invocation(result="many"))
        assert e.value.param == "epochs"
        with pytest.raises(ArgumentError, match="replaces `None`") as e:
            train.bind("s3://x", lr=_invocation(result=None))
        assert e.value.param == "lr"

    def test_a_class_with_one_result_field(self):
        # It declares what `-> int` does, and still comes back as the class
        invocation = Invocation(_invocation().client, respond.component, Response)
        assert invocation.result() == Response(3)
        with pytest.raises(ArgumentError, match="inv.outputs.result") as e:
            typed.bind(True, "n", extra=invocation)
        assert e.value.param == "extra"

    def test_failed_invocation_argument_raises(self):
        with pytest.raises(InvocationFailed):
            train.bind("s3://x", epochs=_invocation(status=V1Statuses.FAILED))

    def test_a_bad_argument_raises_before_waiting(self):
        invocation = _invocation()
        with pytest.raises(ArgumentError) as e:
            typed.bind(invocation, "n", mode="medium")
        assert e.value.param == "mode"
        invocation.client.get_statuses.assert_not_called()

    def test_an_async_invocation_argument_needs_aio(self):
        pending = _invocation()
        with pytest.raises(ArgumentError, match="aio.remote") as e:
            train.bind("s3://x", lr=pending, epochs=AsyncInvocation(_invocation()))
        assert e.value.param == "epochs"
        pending.client.get_statuses.assert_not_called()

    def test_a_bad_result_raises_before_waiting_for_the_next(self):
        for submit in (
            train.bind,
            lambda *args, **kwargs: asyncio.run(train.aio.submit(*args, **kwargs)),
        ):
            pending = _invocation()
            with pytest.raises(ArgumentError) as e:
                submit("s3://x", lr=_invocation(result="fast"), epochs=pending)
            assert e.value.param == "lr"
            pending.client.get_statuses.assert_not_called()

    def test_inline_limit(self):
        # The arguments are stored together, so the limit is on their sum
        half = "x" * (INLINE_LIMIT // 2)
        assert typed.bind(True, half).operation.params["name"].value == half
        with pytest.raises(ArgumentError, match="1 MiB inline limit") as e:
            typed.bind(True, half, extra=half)
        assert e.value.param is None

    def test_bad_arguments(self):
        for args, kwargs, param in [
            ((), {}, None),
            (("s3://x",), {"unknown": 1}, None),
            (("s3://x", 0.1, 3, 4), {}, None),
            (("s3://x",), {"epochs": "abc"}, "epochs"),
        ]:
            with pytest.raises(ArgumentError) as e:
                train.bind(*args, **kwargs)
            assert e.value.param == param

    def test_literal_and_json_checks(self):
        with pytest.raises(ArgumentError) as e:
            typed.bind(True, "n", mode="medium")
        assert e.value.param == "mode"
        with pytest.raises(ArgumentError, match="JSON-portable") as e:
            typed.bind(True, "n", extra=object())
        assert e.value.param == "extra"
