from mock import patch
import os
import pytest
import shutil
import sys
import tempfile
import textwrap

from polyaxon._config.spec import ConfigSpec
from polyaxon._functions.op import SCRIPT_MODULE
from polyaxon._polyaxonfile import OperationSpecification, read_polyaxonfile
from polyaxon._polyaxonfile.check import check_polyaxonfile, collect_references
from polyaxon._polyaxonfile.python import parse_python_ref, read_python_ref
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import PolyaxonfileError, PolyaxonSchemaError
from polyaxon.schemas import V1Component, V1Operation


FILES = {
    "helpers.py": """
        from polyaxon.functions import op


        @op(image="img")
        def helper() -> None:
            pass
    """,
    "jobs.py": """
        from polyaxon.functions import op

        import helpers  # a sibling module, found from the file's folder


        @op(image="img")
        def train(epochs: int = 3) -> int:
            raise RuntimeError("must not run")


        @op(image="img")
        def evaluate() -> None:
            pass


        alias = train
        bound = train.bind(epochs=5)
        value = 3
    """,
    "one_op.py": """
        from polyaxon.functions import op

        from helpers import helper


        @op(image="img")
        def score() -> None:
            pass


        best = score
    """,
    "scheduled.py": """
        from polyaxon.functions import op


        @op(image="img", schedule={"kind": "cron", "cron": "0 0 * * *"})
        def nightly(epochs: int = 3) -> int:
            raise RuntimeError("must not run")


        bound = nightly.bind(epochs=5)
    """,
    "with_main.py": """
        from polyaxon.functions import op


        @op(image="img")
        def train() -> None:
            pass


        main = {"kind": "component", "run": {"kind": "job"}}
    """,
    "models.py": """
        from polyaxon.schemas import V1Component

        component = V1Component.read(
            {"kind": "component", "run": {"kind": "job", "container": {"image": "x"}}}
        )
    """,
    "empty.py": "",
    "remote_call.py": """
        from polyaxon.functions import op


        @op(image="img")
        def train() -> None:
            pass


        train.remote()
    """,
    "broken.py": "raise ValueError('boom')",
    "dict_main.py": """
        main = {
            "kind": "component",
            "run": {"kind": "job", "container": {"image": "x"}},
        }
    """,
    "marker.py": """
        open("imported", "w").close()

        main = {"kind": "operation"}
    """,
    "self_ref.py": """
        main = {"kind": "operation", "pathRef": "./self_ref.py:main"}
    """,
    "pipeline.py": """
        from polyaxon.functions import op


        @op(image="img")
        def train() -> None:
            pass


        main = {
            "kind": "component",
            "run": {
                "kind": "dag",
                "operations": [{"name": "train", "pathRef": "./pipeline.py:train"}],
            },
        }
    """,
    "op.yaml": """
        kind: operation
        pathRef: ./jobs.py:train
    """,
    "one_op_ref.yaml": """
        kind: operation
        pathRef: ./one_op.py
    """,
    "dags/flow.yaml": """
        kind: component
        run:
          kind: dag
          operations:
          - name: train
            pathRef: ../jobs.py:train
          - name: evaluate
            pathRef: ../jobs.py:evaluate
    """,
    "a/settings.py": "IMAGE = 'a:1'",
    "a/jobs.py": """
        from polyaxon.functions import op

        import settings


        @op(image=settings.IMAGE)
        def train() -> None:
            pass
    """,
    "b/settings.py": "IMAGE = 'b:1'",
    "b/jobs.py": """
        from polyaxon.functions import op

        import settings


        @op(image=settings.IMAGE)
        def train() -> None:
            pass
    """,
    "remote.yaml": """
        kind: operation
        urlRef: https://example.com/flow.yaml
    """,
}


@pytest.mark.polyaxonfile_mark
class TestPythonRefs(BaseTestCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        for name, content in FILES.items():
            os.makedirs(os.path.join(directory, os.path.dirname(name)), exist_ok=True)
            with open(os.path.join(directory, name), "w") as f:
                f.write(textwrap.dedent(content))
        # An `@op` file must be under the working directory to get a ref.
        cwd = os.getcwd()
        os.chdir(directory)
        self.addCleanup(os.chdir, cwd)
        self.addCleanup(sys.modules.pop, "helpers", None)

    def test_parse_python_ref(self):
        assert parse_python_ref("jobs.py") == ("jobs.py", None)
        assert parse_python_ref("dir/jobs.py:train") == ("dir/jobs.py", "train")
        assert parse_python_ref(r"C:\work\jobs.py:train") == (
            r"C:\work\jobs.py",
            "train",
        )
        for value in ("jobs.yaml", "jobs.py:", "jobs.py:bad-name", None, 3):
            assert parse_python_ref(value) is None, value

    def test_op_becomes_its_component_without_running(self):
        component, name = read_python_ref("jobs.py:train")

        assert name == "train"
        assert isinstance(component, V1Component)
        # The ref the worker imports, as with `python jobs.py`
        assert component.container.args == ["--ref", "jobs.py:train"]

    def test_bound_operation_becomes_its_operation(self):
        operation, name = read_python_ref("jobs.py:bound")

        assert name == "bound"
        assert isinstance(operation, V1Operation)
        assert operation.params["epochs"].value == 5

    def test_models_and_mappings_pass_through(self):
        component, _ = read_python_ref("models.py:component")
        assert isinstance(component, V1Component)
        assert component.run.container.image == "x"

        main, name = read_python_ref("with_main.py:main")
        assert name == "main"
        assert main == {"kind": "component", "run": {"kind": "job"}}

    def test_bare_file_prefers_main(self):
        main, name = read_python_ref("with_main.py")

        assert name == "main"
        assert main["kind"] == "component"

    def test_bare_file_selects_the_only_op_it_defines(self):
        # `helper` is imported and `best` is an alias: neither counts
        component, name = read_python_ref("one_op.py")

        assert name == "score"
        assert component.container.args == ["--ref", "one_op.py:score"]

    def test_bare_file_with_several_ops_lists_them(self):
        with self.assertRaises(PolyaxonfileError) as e:
            read_python_ref("jobs.py")
        assert "several ops: evaluate, train" in str(e.exception)

    def test_bare_file_without_entry_point(self):
        with self.assertRaises(PolyaxonfileError) as e:
            read_python_ref("empty.py")
        assert "no entry point" in str(e.exception)

    def test_invalid_references(self):
        for ref, message in (
            ("jobs.yaml", "isn't a Python reference"),
            ("missing.py", "does not exist"),
            ("jobs.py:missing", "has no `missing`"),
            ("jobs.py:value", "is a `int`"),
            ("broken.py", "boom"),
        ):
            with self.subTest(ref=ref), self.assertRaises(PolyaxonfileError) as e:
                read_python_ref(ref)
            assert message in str(e.exception)

    def test_top_level_remote_call_raises_instead_of_submitting(self):
        with patch("polyaxon._functions.runs.RunClient") as client:
            with self.assertRaises(PolyaxonfileError) as e:
                read_python_ref("remote_call.py:train")
        assert "top-level" in str(e.exception)
        client.assert_not_called()

    def test_config_spec_refuses_python_without_importing(self):
        with self.assertRaises(PolyaxonSchemaError):
            ConfigSpec.read_from("marker.py")
        assert not os.path.exists("imported")

    def test_check_reads_a_python_source(self):
        specification = check_polyaxonfile(
            polyaxonfile=["dict_main.py"], is_cli=False, verbose=False
        )

        assert specification.component.run.container.image == "x"

    def test_check_keeps_an_op_schedule(self):
        for name in ("nightly", "bound"):
            operation = check_polyaxonfile(
                polyaxonfile=["scheduled.py:" + name], is_cli=False, verbose=False
            )
            compiled = OperationSpecification.compile_operation(operation)

            assert compiled.schedule.to_dict() == {"kind": "cron", "cron": "0 0 * * *"}

    def test_check_refuses_a_python_overlay(self):
        with self.assertRaises(PolyaxonfileError):
            check_polyaxonfile(
                polyaxonfile=["dict_main.py", "marker.py"], is_cli=False, verbose=False
            )
        assert not os.path.exists("imported")

    def test_path_ref_reads_an_op(self):
        operation = collect_references(read_polyaxonfile("op.yaml"), "op.yaml")

        # The authored ref stays next to the component it resolves to
        assert operation.path_ref == "./jobs.py:train"
        assert operation.component.container.args == ["--ref", "jobs.py:train"]

    def test_path_ref_bare_file_selects_the_only_op(self):
        path = "one_op_ref.yaml"
        operation = collect_references(read_polyaxonfile(path), path)

        assert operation.component.container.args == ["--ref", "one_op.py:score"]

    def test_dag_path_refs_resolve_from_their_file(self):
        path = "dags/flow.yaml"
        component = collect_references(read_polyaxonfile(path), path)

        train, evaluate = component.run.operations
        assert train.component.container.args == ["--ref", "jobs.py:train"]
        assert evaluate.component.container.args == ["--ref", "jobs.py:evaluate"]

    @patch("polyaxon._config.spec.ConfigSpec.read_from_custom_hub")
    def test_remote_content_cannot_import_python(self, read_from_custom_hub):
        read_from_custom_hub.return_value = {
            "kind": "operation",
            "pathRef": "./marker.py",
        }
        with self.assertRaises(PolyaxonfileError) as e:
            check_polyaxonfile(hub="acme/flow:v1", is_cli=False, verbose=False)
        assert "can't be resolved from hubRef `acme/flow:v1`" in str(
            e.exception.__cause__
        )

        with patch("polyaxon._config.spec.ConfigSpec.read_from_url") as read:
            read.return_value = {
                "kind": "component",
                "run": {
                    "kind": "dag",
                    "operations": [{"name": "a", "pathRef": "./marker.py"}],
                },
            }
            with self.assertRaises(PolyaxonfileError) as e:
                check_polyaxonfile(
                    polyaxonfile=["remote.yaml"], is_cli=False, verbose=False
                )
        assert "can't be resolved from urlRef `https://example.com/flow.yaml`" in str(
            e.exception.__cause__
        )
        assert not os.path.exists("imported")

    def test_path_ref_cycle_includes_the_name(self):
        # The bare source selects `main`, the key the ref names
        with self.assertRaises(PolyaxonfileError) as e:
            check_polyaxonfile(
                polyaxonfile=["self_ref.py"], is_cli=False, verbose=False
            )
        assert "reference cycle" in str(e.exception.__cause__)
        assert "self_ref.py:main` -> pathRef" in str(e.exception.__cause__)

    def test_path_ref_to_another_name_in_the_source_file(self):
        specification = check_polyaxonfile(
            polyaxonfile=["pipeline.py"], is_cli=False, verbose=False
        )

        (train,) = specification.component.run.operations
        assert train.component.container.args == ["--ref", "pipeline.py:train"]

    def test_same_named_siblings_load_from_their_own_folder(self):
        a, _ = read_python_ref("a/jobs.py:train")
        b, _ = read_python_ref("b/jobs.py:train")

        assert a.container.image == "a:1"
        assert b.container.image == "b:1"
        assert "settings" not in sys.modules

    def test_script_module_and_path_are_restored(self):
        script = object()
        path = list(sys.path)
        with patch.dict(sys.modules, {SCRIPT_MODULE: script}):
            read_python_ref("jobs.py:train")
            with self.assertRaises(PolyaxonfileError):
                read_python_ref("broken.py")
            assert sys.modules[SCRIPT_MODULE] is script
        assert sys.path == path

        sys.modules.pop(SCRIPT_MODULE, None)
        read_python_ref("jobs.py:train")
        assert SCRIPT_MODULE not in sys.modules
