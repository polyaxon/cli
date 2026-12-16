import json
from mock import patch
import os
from pathlib import Path
import pytest
import tempfile
from types import SimpleNamespace

import click

from polyaxon._cli.check import check
from polyaxon._cli.run import run
from polyaxon._client.run import RunClient
from polyaxon._flow.run.enums import V1RunPending
from polyaxon._polyaxonfile.specs import (
    CompiledOperationSpecification,
    OperationSpecification,
)
from polyaxon._sdk.schemas.v1_run import V1Run
from polyaxon._sdk.schemas.v1_run_settings import V1RunSettings
from polyaxon._utils.cli_constants import SYMLINK_MODES
from polyaxon.exceptions import ApiException
from tests.test_cli.utils import BaseCommandTestCase, temp_cwd


def _compile(op_spec):
    return OperationSpecification.compile_operation(
        OperationSpecification.read(op_spec.to_dict())
    )


@pytest.mark.cli_mark
class TestCliRun(BaseCommandTestCase):
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_explicit_null_run_is_rejected_before_submission(
        self, create_run, resolve_project
    ):
        resolve_project.return_value = ("owner", None, "project")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cleared.yaml"
            for kind in (None, "component", "operation"):
                prefix = "kind: {}\n".format(kind) if kind else ""
                source.write_text(
                    prefix + "component:\n"
                    "  run: {kind: job, container: {image: busybox:1.36}}\n"
                    "run: null\n"
                )
                for command, args in (
                    (check, ["-f", str(source)]),
                    (run, ["--project=owner/project", "-f", str(source)]),
                ):
                    with self.subTest(kind=kind, command=command.name):
                        result = self.runner.invoke(command, args)

                        assert result.exit_code == 1, (result.output, result.exception)
                        output = " ".join(result.output.lower().split())
                        assert "resolved polyaxonfile has no run" in output
                        create_run.assert_not_called()

    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_python_component_with_null_run_is_rejected_before_submission(
        self, create_run, resolve_project
    ):
        resolve_project.return_value = ("owner", None, "project")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cleared_component.py"
            source.write_text(
                "from polyaxon.schemas import V1Component, V1Job\n"
                "from polyaxon._k8s.k8s_schemas import V1Container\n"
                "component = V1Component(\n"
                "    component=V1Component(\n"
                "        run=V1Job(container=V1Container(image='busybox:1.36')),\n"
                "    ),\n"
                "    run=None,\n"
                ")\n"
            )
            for command, args in (
                (check, ["-f", "{}:component".format(source)]),
                (
                    run,
                    ["--project=owner/project", "-f", "{}:component".format(source)],
                ),
            ):
                with self.subTest(command=command.name):
                    result = self.runner.invoke(command, args)

                    assert result.exit_code == 1, (result.output, result.exception)
                    output = " ".join(result.output.lower().split())
                    assert "resolved polyaxonfile has no run" in output
                    create_run.assert_not_called()

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_preserves_authored_nulls_in_submitted_content(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="shared",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "nulls.yaml"
            for strategy in ("pre_merge", "isnull"):
                with self.subTest(strategy=strategy):
                    create_run.reset_mock()
                    source.write_text(
                        "component:\n"
                        "  queue: base\n"
                        "  run: {kind: job, container: {image: busybox:1.36}}\n"
                        "queue: null\n"
                        "termination: null\n"
                        "run: null\n"
                        f"patchStrategy: {strategy}\n"
                    )

                    result = self.runner.invoke(
                        run, ["--project=owner/project", "-f", str(source)]
                    )

                    assert result.exit_code == 0, (result.output, result.exception)
                    create_run.assert_called_once()
                    submitted = json.loads(create_run.call_args.kwargs["body"].content)
                    assert submitted["run"] is None
                    assert submitted["queue"] is None
                    assert submitted["termination"] is None
                    assert "version" not in submitted
                    compiled = OperationSpecification.compile_operation(
                        OperationSpecification.read(submitted)
                    )
                    assert compiled.queue == "base"
                    assert compiled.run.container.image == "busybox:1.36"

    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_shared_file_reports_server_version_error(
        self, create_run, resolve_project
    ):
        resolve_project.return_value = ("owner", None, "project")
        error = ApiException(status=400, reason="Bad Request")
        error.body = '["The Polyaxonfile `version` must be specified."]'
        create_run.side_effect = error
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yaml"
            source.write_text("run: {kind: job, container: {image: busybox:1.36}}\n")

            result = self.runner.invoke(
                run, ["--project=owner/project", "-f", str(source)]
            )

        assert result.exit_code == 1, (result.output, result.exception)
        assert "The Polyaxonfile `version` must be specified." in result.output
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert "version" not in submitted
        assert "component" not in submitted
        assert submitted["run"]["container"]["image"] == "busybox:1.36"

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_python_component_preserves_explicit_schema_version(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="typed",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "typed.py"
            source.write_text(
                "from polyaxon.schemas import V1Component, V1IO, V1Job\n"
                "from polyaxon._k8s.k8s_schemas import V1Container\n"
                "component = V1Component(\n"
                "    version=1.1,\n"
                "    inputs=[V1IO(name='epochs', type='int')],\n"
                "    run=V1Job(container=V1Container(\n"
                "        image='busybox:1.36',\n"
                "        command=['sh', '-c'],\n"
                "        args=['echo {{ epochs }}'],\n"
                "    )),\n"
                ")\n"
            )

            result = self.runner.invoke(
                run,
                [
                    "--project=owner/project",
                    "-f",
                    "{}:component".format(source),
                    "-P",
                    "epochs=1",
                ],
            )

        assert result.exit_code == 0, (result.output, result.exception)
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted["version"] == 1.1
        assert submitted["kind"] == "operation"
        assert submitted["params"] == {"epochs": {"value": "1"}}
        assert submitted["component"]["kind"] == "component"
        assert submitted["component"]["version"] == 1.1
        assert submitted["component"]["run"]["container"]["image"] == "busybox:1.36"

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_python_op(self, create_run, resolve_project, dashboard, cache):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="train",
            settings=V1RunSettings(),
        )
        with temp_cwd():
            Path("jobs.py").write_text(
                "from polyaxon.functions import op\n"
                "@op(image='img')\n"
                "def train(epochs: int = 3) -> None:\n"
                "    raise RuntimeError('must not run')\n"
            )

            result = self.runner.invoke(
                run,
                ["--project=owner/project", "-f", "jobs.py:train", "-P", "epochs=5"],
            )

        assert result.exit_code == 0, (result.output, result.exception)
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted["params"] == {"epochs": {"value": "5"}}
        assert submitted["component"]["container"]["args"] == [
            "--ref",
            "jobs.py:train",
        ]

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_shared_file_submits_native_content(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="shared",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yml"
            for kind in (None, "operation"):
                with self.subTest(kind=kind):
                    create_run.reset_mock()
                    content = {
                        "inputs": [{"name": "count", "type": "int"}],
                        "params": {"count": 3},
                        "presets": ["team-defaults"],
                        "run": {
                            "kind": "job",
                            "container": {
                                "image": "busybox:1.36",
                                "command": ["sh", "-c"],
                                "args": ['echo "{{ count }} {{ message }}"'],
                                "resources": {"limits": {"nvidia.com/gpu": 1}},
                            },
                        },
                    }
                    if kind:
                        content["kind"] = kind
                    source.write_text(json.dumps(content))

                    result = self.runner.invoke(
                        run,
                        [
                            "--project=owner/project",
                            "-f",
                            str(source),
                            "-P",
                            "message=from-cli",
                        ],
                    )

                    assert result.exit_code == 0, (result.output, result.exception)
                    create_run.assert_called_once()
                    body = create_run.call_args.kwargs["body"]
                    assert isinstance(body.content, str)
                    submitted = json.loads(body.content)
                    assert "component" not in submitted
                    assert submitted["run"] == content["run"]
                    assert submitted["inputs"] == content["inputs"]
                    assert submitted["params"] == {
                        "count": {"value": 3},
                        "message": {"value": "from-cli"},
                    }
                    assert submitted["presets"] == ["team-defaults"]

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_inline_options_submit_the_shortcut_source(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="inline",
            settings=V1RunSettings(),
        )

        result = self.runner.invoke(
            run,
            [
                "--project=owner/project",
                "--image",
                "busybox:1.36",
                "--cmd",
                'echo "$MESSAGE"',
                "--env",
                "MESSAGE=hello",
                "--cpu",
                "500m..1",
                "--memory",
                "512Mi..1Gi",
            ],
        )

        assert result.exit_code == 0, (result.output, result.exception)
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted == {
            "container": {"image": "busybox:1.36"},
            "cmd": ['echo "$MESSAGE"'],
            "env": {"MESSAGE": "hello"},
            "resources": {"cpu": "500m..1", "memory": "512Mi..1Gi"},
        }
        compiled = OperationSpecification.compile_operation(
            OperationSpecification.read(submitted)
        )
        assert compiled.run.kind == "job"
        container = compiled.run.container
        assert container.image == "busybox:1.36"
        assert container.command == ["/bin/sh", "-c"]
        assert container.args == ['set -e\necho "$MESSAGE"']
        assert [(var.name, var.value) for var in container.env] == [
            ("MESSAGE", "hello")
        ]
        assert container.resources == {
            "requests": {"cpu": "500m", "memory": "512Mi"},
            "limits": {"cpu": "1", "memory": "1Gi"},
        }

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_sandbox_submits_the_authored_plugin(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="sandbox",
            settings=V1RunSettings(),
        )

        result = self.runner.invoke(
            run,
            ["--project=owner/project", "--sandbox", "--image", "python:3.12"],
        )

        assert result.exit_code == 0, (result.output, result.exception)
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        # Authored intent only: the converter adds the sandbox port and bootstrap.
        assert submitted == {
            "container": {"image": "python:3.12"},
            "plugins": {"sandbox": True},
        }
        compiled = OperationSpecification.compile_operation(
            OperationSpecification.read(submitted)
        )
        assert compiled.run.kind == "service"
        assert compiled.run.ports is None
        assert compiled.plugins.sandbox is True

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_kindless_path_patch_preserves_base_fields_and_param_metadata(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="shared",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "base.yaml").write_text(
                "inputs: [{name: count, type: int, isOptional: true, value: 1}]\n"
                "params:\n"
                "  count: 1\n"
                "  message: {value: base, contextOnly: true, toEnv: MESSAGE}\n"
                "run:\n"
                "  kind: job\n"
                "  container:\n"
                "    image: busybox:1.36\n"
                "    command: [sh, -c]\n"
                "    args: ['echo \"base count={{ count }} message={{ message }}\"']\n"
            )
            source = root / "from-path.yaml"
            source.write_text(
                "pathRef: ./base.yaml\n"
                "params: {count: 3}\n"
                "run: {container: {image: busybox:1.37}}\n"
            )

            checked = self.runner.invoke(check, ["-f", str(source)])
            result = self.runner.invoke(
                run, ["--project=owner/project", "-f", str(source)]
            )

        assert checked.exit_code == 0, (checked.output, checked.exception)
        assert result.exit_code == 0, (result.output, result.exception)
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted["pathRef"] == "./base.yaml"
        assert submitted["component"]["run"]["container"]["image"] == "busybox:1.36"
        assert submitted["run"]["container"] == {"image": "busybox:1.37"}
        assert submitted["params"] == {"count": {"value": 3}}
        assert "version" not in submitted

        compiled, params = OperationSpecification.compile_operation_with_params(
            OperationSpecification.read(submitted)
        )
        compiled = CompiledOperationSpecification.apply_params(compiled, params)
        compiled = CompiledOperationSpecification.apply_operation_contexts(compiled)
        compiled = CompiledOperationSpecification.apply_runtime_contexts(compiled)
        assert compiled.run.kind == "job"
        assert compiled.run.container.image == "busybox:1.37"
        assert compiled.run.container.command == ["sh", "-c"]
        assert compiled.run.container.args == ['echo "base count=3 message=base"']
        assert compiled.inputs[0].name == "count"
        assert compiled.inputs[0].value == 3
        message = next(io for io in compiled.contexts if io.name == "message")
        assert message.value == "base"
        assert message.to_env == "MESSAGE"

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_shared_reference_with_multiple_files(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="shared",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            templates = root / "templates"
            templates.mkdir()
            (templates / "job.yml").write_text(
                "inputs: [{name: count, type: int}]\n"
                "params: {count: 1}\n"
                "run:\n"
                "  kind: job\n"
                "  container:\n"
                "    image: busybox:1.36\n"
                "    resources: {limits: {nvidia.com/gpu: 1}}\n"
            )
            source = root / "run.yml"
            source.write_text(
                "pathRef: ./templates/job.yml\n"
                "params: {count: 2}\n"
                "run:\n"
                "  container: {image: local:v1}\n"
            )
            first = root / "first.yml"
            first.write_text(
                "patchStrategy: post_merge\n"
                "params: {count: 5}\n"
                "run:\n"
                "  container: {image: first:v2}\n"
            )
            second = root / "second.yml"
            second.write_text(
                "patchStrategy: pre_merge\n"
                "params: {count: 7}\n"
                "run:\n"
                "  container: {image: second:v3}\n"
                "  environment:\n"
                "    annotations: {source: second}\n"
            )

            result = self.runner.invoke(
                run,
                [
                    "--project=owner/project",
                    "-f",
                    str(source),
                    "-f",
                    str(first),
                    "-f",
                    str(second),
                ],
            )

        assert result.exit_code == 0, (result.output, result.exception)
        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted["pathRef"] == "./templates/job.yml"
        assert "component" not in submitted["component"]
        assert submitted["component"]["params"] == {"count": {"value": 1}}
        assert submitted["component"]["run"]["container"]["image"] == "busybox:1.36"
        assert submitted["params"] == {"count": {"value": 5}}
        assert submitted["run"]["container"]["image"] == "first:v2"
        assert submitted["run"]["environment"]["annotations"] == {"source": "second"}

        compiled = OperationSpecification.compile_operation(
            OperationSpecification.read(submitted)
        )
        assert compiled.run.container.image == "first:v2"
        assert compiled.run.container.resources == {"limits": {"nvidia.com/gpu": 1}}

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_run_dag_file_overlays_resolve_relative_references(
        self, create_run, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        create_run.return_value = V1Run(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="shared",
            settings=V1RunSettings(),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            overlays = root / "overlays"
            overlays.mkdir()
            (root / "job.yaml").write_text(
                "run: {kind: job, container: {image: base:v1}}\n"
            )
            (overlays / "job.yaml").write_text(
                "run: {kind: job, container: {image: overlay:v2}}\n"
            )
            source = root / "base.yaml"
            source.write_text(
                "run:\n"
                "  kind: dag\n"
                "  operations:\n"
                "    - {name: existing, pathRef: ./job.yaml}\n"
            )
            overlay = overlays / "extra.yaml"
            for typed in (True, False):
                with self.subTest(typed=typed):
                    create_run.reset_mock()
                    overlay.write_text(
                        "pathRef: ./ignored.yaml\n"
                        "component: {pathRef: ./ignored-base.yaml}\n"
                        "run:\n"
                        + ("  kind: dag\n" if typed else "")
                        + "  operations:\n"
                        "    - name: added\n"
                        "      pathRef: ./job.yaml\n"
                        "      schedule: null\n"
                        "      matrix: null\n"
                    )
                    files = ["-f", str(source), "-f", str(overlay)]

                    checked = self.runner.invoke(check, files)
                    result = self.runner.invoke(
                        run, ["--project=owner/project", *files]
                    )

                    assert checked.exit_code == 0, (checked.output, checked.exception)
                    assert result.exit_code == 0, (result.output, result.exception)
                    create_run.assert_called_once()
                    submitted = json.loads(create_run.call_args.kwargs["body"].content)
                    assert "pathRef" not in submitted
                    assert "component" not in submitted
                    operations = submitted["run"]["operations"]
                    assert [op["name"] for op in operations] == ["existing", "added"]
                    existing, added = operations
                    assert existing["component"]["run"]["container"]["image"] == (
                        "base:v1"
                    )
                    assert added["component"]["run"]["container"]["image"] == (
                        "overlay:v2"
                    )
                    assert added["pathRef"] == "./job.yaml"
                    assert added["schedule"] is None
                    assert added["matrix"] is None
                    assert "kind" not in added
                    assert "schedule" not in existing
                    assert "matrix" not in existing

                    compiled = OperationSpecification.compile_operation(
                        OperationSpecification.read(submitted)
                    )
                    CompiledOperationSpecification.apply_operation_contexts(compiled)
                    for name, image in (
                        ("existing", "base:v1"),
                        ("added", "overlay:v2"),
                    ):
                        effective = compiled.run.get_effective_op(name)
                        assert effective.run.container.image == image

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_relative_path_ref_submits_resolved_component(
        self, run_client, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=None,
            settings=V1RunSettings(),
        )
        client.client.sanitize_for_serialization.return_value = {}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            templates = root / "templates"
            templates.mkdir()
            (templates / "job.yml").write_text(
                "kind: component\n"
                "inputs:\n"
                "  - name: message\n"
                "    type: str\n"
                "    isOptional: true\n"
                "run:\n"
                "  kind: job\n"
                "  container: {image: busybox:1.36}\n"
            )
            source = root / "run.yml"
            source.write_text(
                "kind: operation\n"
                "pathRef: ./templates/job.yml\n"
                "runPatch:\n"
                "  container: {image: patched:v2}\n"
            )

            result = self.runner.invoke(
                run,
                [
                    "--project=owner/project",
                    "-f",
                    str(source),
                    "-P",
                    "message=from-cli",
                ],
            )

        assert result.exit_code == 0, (result.output, result.exception)
        client.create.assert_called_once()
        submitted = client.create.call_args.kwargs["content"]
        assert submitted.path_ref == "./templates/job.yml"
        assert submitted.component.run.container.image == "busybox:1.36"
        assert submitted.params["message"].value == "from-cli"
        assert submitted.run_patch["container"]["image"] == "patched:v2"

        stored = OperationSpecification.read(submitted.to_dict())
        compiled = OperationSpecification.compile_operation(stored)
        assert compiled.run.container.image == "patched:v2"

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_multiple_files_preserves_legacy_patch_order(
        self, run_client, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=None,
            settings=V1RunSettings(),
        )
        client.client.sanitize_for_serialization.return_value = {}

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "base.yml"
            base.write_text(
                "kind: operation\n"
                "component:\n"
                "  run:\n"
                "    kind: job\n"
                "    container: {image: base:v1}\n"
                "runPatch:\n"
                "  container: {image: initial:v1}\n"
            )
            first = Path(directory) / "first.yml"
            first.write_text(
                "kind: operation\n"
                "patchStrategy: post_merge\n"
                "runPatch:\n"
                "  container: {image: first:v2}\n"
            )
            second = Path(directory) / "second.yml"
            second.write_text(
                "kind: operation\n"
                "patchStrategy: pre_merge\n"
                "runPatch:\n"
                "  container: {image: second:v3}\n"
                "  environment:\n"
                "    annotations: {source: second}\n"
            )

            result = self.runner.invoke(
                run,
                [
                    "--project=owner/project",
                    "-f",
                    str(base),
                    "-f",
                    str(first),
                    "-f",
                    str(second),
                ],
            )

        assert result.exit_code == 0, (result.output, result.exception)
        client.create.assert_called_once()
        submitted = client.create.call_args.kwargs["content"]
        assert submitted.component.run.container.image == "base:v1"
        assert submitted.run_patch["container"]["image"] == "first:v2"
        assert submitted.run_patch["environment"]["annotations"] == {"source": "second"}

        stored = OperationSpecification.read(submitted.to_dict())
        compiled = OperationSpecification.compile_operation(stored)
        assert compiled.run.container.image == "first:v2"
        assert compiled.run.environment.annotations == {"source": "second"}

    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_component_file_submits_wrapped_operation(
        self, run_client, resolve_project, dashboard, cache
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=None,
            settings=V1RunSettings(),
        )
        client.client.sanitize_for_serialization.return_value = {}

        result = self.runner.invoke(
            run,
            [
                "--project=owner/project",
                "--file=tests/fixtures/plain/simple_job.yml",
            ],
        )

        assert result.exit_code == 0, (result.output, result.exception)
        client.create.assert_called_once()
        submitted = client.create.call_args.kwargs["content"]
        assert submitted.kind == "operation"
        assert submitted.component.kind == "component"
        assert submitted.component.run.container.image == "python-with-boto3"
        assert submitted.component.run.container.command == "python download-s3-bucket"

        stored = OperationSpecification.read(submitted.to_dict())
        compiled = OperationSpecification.compile_operation(stored)
        assert compiled.run.container.image == "python-with-boto3"
        assert compiled.run.container.command == "python download-s3-bucket"
        assert compiled.run.container.resources == {
            "requests": {"nvidia.com/gpu": 1},
            "limits": {"nvidia.com/gpu": 1},
        }
        assert compiled.run.to_dict()["volumes"][0] == {
            "name": "foo",
            "secret": {"secretName": "mysecret"},
        }

    @patch("polyaxon._cli.run._run")
    @patch("polyaxon._cli.context.resolve_project")
    def test_run_strict_params(self, resolve_project, run_operation):
        resolve_project.return_value = ("owner", None, "project")
        cases = (
            ([], None),
            (["--strict-params"], True),
            (["--no-strict-params"], False),
        )
        for options, strict_params in cases:
            with self.subTest(strict_params=strict_params):
                run_operation.reset_mock()
                result = self.runner.invoke(
                    run,
                    [
                        "--project=owner/project",
                        "--file=tests/fixtures/plain/simple_job.yml",
                        "-P",
                        "extra=1",
                        *options,
                    ],
                )
                if strict_params:
                    assert result.exit_code == 1, result.output
                    assert "undeclared param" in result.output
                    run_operation.assert_not_called()
                else:
                    assert result.exit_code == 0, (result.output, result.exception)
                    run_operation.assert_called_once()
                    op_spec = run_operation.call_args.kwargs["op_spec"]
                    assert op_spec.strict_params is strict_params
                    assert op_spec.params["extra"].value == "1"

    @patch("polyaxon._cli.run._run")
    @patch("polyaxon._cli.context.resolve_project")
    def test_run_without_cache_option(self, resolve_project, run_operation):
        resolve_project.return_value = ("owner", None, "project")

        result = self.runner.invoke(
            run,
            [
                "--project=owner/project",
                "--file={}".format(
                    os.path.abspath("tests/fixtures/plain/simple_job.yml")
                ),
            ],
        )

        assert result.exit_code == 0, result.output
        assert run_operation.call_count == 1
        # Unset: the spec's `symlinkMode`, else skip
        assert run_operation.call_args.kwargs["symlink_mode"] is None
        assert run_operation.call_args.kwargs["symlink_report_limit"] == 20

    @patch("polyaxon._cli.run._run")
    @patch("polyaxon._cli.context.resolve_project")
    def test_run_symlink_options(self, resolve_project, run_operation):
        resolve_project.return_value = ("owner", None, "project")
        for mode in SYMLINK_MODES:
            with self.subTest(mode=mode):
                result = self.runner.invoke(
                    run,
                    [
                        "--project=owner/project",
                        "--file=tests/fixtures/plain/simple_job.yml",
                        "--upload",
                        "--symlink-mode",
                        mode,
                        "--symlink-report-limit",
                        "2",
                    ],
                )
                assert result.exit_code == 0, (result.output, result.exception)
                assert run_operation.call_args.kwargs["symlink_mode"] == mode
                assert run_operation.call_args.kwargs["symlink_report_limit"] == 2

    @patch("polyaxon._cli.run._run")
    def test_run_invalid_symlink_options(self, run_operation):
        for options in (
            ["--symlink-mode", "preserve"],
            ["--symlink-report-limit", "-1"],
        ):
            result = self.runner.invoke(run, options)
            assert result.exit_code == 2, result.output
        run_operation.assert_not_called()

    @patch("polyaxon._cli.operations.approve")
    @patch("polyaxon._polyaxonfile.CompiledOperationSpecification.read")
    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_upload_and_mount_only_symlinks(
        self, run_client, resolve_project, dashboard, cache, read_spec, approve
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=V1RunPending.UPLOAD,
            settings=V1RunSettings(),
            content={},
        )
        client.client.sanitize_for_serialization.return_value = {}
        client._no_op = False
        client._is_offline = False
        client._manual_exceptions_handling = True

        def upload_directory(**kwargs):
            return RunClient.upload_artifacts_dir(client, **kwargs)

        client.upload_artifacts_dir.side_effect = upload_directory
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "content.txt"
            source.write_text("content")
            root = Path(directory) / "upload"
            root.mkdir()
            (root / "link").symlink_to(source)
            read_spec.return_value.get_resolved_mount.return_value = [
                SimpleNamespace(path_from=str(root), path_to="uploads")
            ]
            for upload_args in (
                ["--upload", "--upload-from", str(root)],
                ["--mount", str(root)],
            ):
                for mode, spec_mode in (
                    (None, None),
                    ("error", None),
                    # The spec's, unless the flag is given
                    (None, "error"),
                    ("skip", "error"),
                ):
                    used = mode or spec_mode or "skip"
                    with self.subTest(
                        upload=upload_args[0], mode=mode, spec_mode=spec_mode
                    ):
                        client.reset_mock()
                        approve.reset_mock()
                        read_spec.return_value.symlink_mode = spec_mode
                        args = [
                            "--project=owner/project",
                            "--file=tests/fixtures/plain/simple_job.yml",
                            *upload_args,
                            "--symlink-report-limit",
                            "2",
                        ]
                        if mode:
                            args += ["--symlink-mode", mode]
                        result = self.runner.invoke(run, args)
                        assert result.exit_code == 1, (
                            result.output,
                            result.exception,
                        )
                        assert client.create.call_args.kwargs["pending"] == (
                            V1RunPending.UPLOAD
                        )
                        client.log_failed.assert_called_once()
                        status = client.log_failed.call_args.kwargs
                        assert status["reason"] == (
                            "OperationCli" if used == "error" else "UploadEmpty"
                        )
                        if used == "skip":
                            assert str(root) in status["message"]
                            assert "symlink mode `skip`" in status["message"]
                            assert "--symlink-mode resolve-safe" in status["message"]
                            assert "`symlinkMode`" in status["message"]
                        approve.assert_not_called()
                        client.upload_artifacts.assert_not_called()
                        kwargs = client.upload_artifacts_dir.call_args.kwargs
                        assert kwargs["symlink_mode"] == used
                        assert kwargs["symlink_report_limit"] == 2

    @patch("polyaxon._cli.operations.approve")
    @patch("polyaxon._polyaxonfile.CompiledOperationSpecification.read")
    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_output_still_uploads_and_approves(
        self, run_client, resolve_project, dashboard, cache, read_spec, approve
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=V1RunPending.UPLOAD,
            settings=V1RunSettings(),
            content={},
        )
        client.client.sanitize_for_serialization.return_value = {"name": "run"}
        client.upload_artifacts_dir.return_value = SimpleNamespace(status_code=200)
        with tempfile.TemporaryDirectory() as directory:
            read_spec.return_value.get_resolved_mount.return_value = [
                SimpleNamespace(path_from=directory, path_to="code")
            ]
            path = os.path.join(directory, "run.json")
            result = self.runner.invoke(
                run,
                [
                    "--project=owner/project",
                    "--file=tests/fixtures/plain/simple_job.yml",
                    "--mount",
                    directory,
                    "-o",
                    "path={}".format(path),
                ],
            )
            assert result.exit_code == 0, (result.output, result.exception)
            with open(path) as f:
                assert json.load(f) == {"name": "run", "url": "run-url"}
        # The run starts: its mount is uploaded, then it's approved
        client.upload_artifacts_dir.assert_called_once()
        approve.assert_called_once()

    @patch("polyaxon._cli.operations.approve")
    @patch("polyaxon._cli.operations.upload")
    @patch("polyaxon._polyaxonfile.CompiledOperationSpecification.read")
    @patch("polyaxon._utils.cache.cache")
    @patch("polyaxon._cli.dashboard.get_dashboard_url", return_value="run-url")
    @patch("polyaxon._cli.context.resolve_project")
    @patch("polyaxon._client.run.RunClient")
    def test_run_upload_goes_to_the_builder(
        self, run_client, resolve_project, dashboard, cache, read_spec, upload, approve
    ):
        resolve_project.return_value = ("owner", None, "project")
        client = run_client.return_value
        # The run waits on its image: the builder takes the upload and the approval
        client.create.return_value = SimpleNamespace(
            uuid="8aac02e3a62a4f0aaa257c59da5eab80",
            name="run",
            pending=V1RunPending.BUILD,
            settings=V1RunSettings(build={"uuid": "build1", "name": "build"}),
            content={},
        )
        client.client.sanitize_for_serialization.return_value = {}
        read_spec.return_value.get_resolved_mount.return_value = []
        read_spec.return_value.symlink_mode = None
        calls = []

        def record(action):
            def call(**kwargs):
                calls.append((action, click.get_current_context().obj["run_uuid"]))

            return call

        upload.side_effect = record("upload")
        approve.side_effect = record("approve")
        result = self.runner.invoke(
            run,
            [
                "--project=owner/project",
                "--file=tests/fixtures/plain/simple_job.yml",
                "--upload",
            ],
        )
        assert result.exit_code == 0, (result.output, result.exception)
        assert calls == [("upload", "build1"), ("approve", "build1")]


@pytest.mark.cli_mark
class TestCliRunInlineOptions(BaseCommandTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch(
            "polyaxon._cli.context.resolve_project",
            return_value=("owner", None, "project"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("polyaxon._cli.run._run")
        self.run_operation = patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, *args):
        self.run_operation.reset_mock()
        return self.runner.invoke(run, ["--project=owner/project", *args])

    def get_op_spec(self, *args):
        result = self.invoke(*args)
        assert result.exit_code == 0, (result.output, result.exception)
        self.run_operation.assert_called_once()
        return self.run_operation.call_args.kwargs["op_spec"]

    def assert_rejected(self, message, *args):
        result = self.invoke(*args)
        assert result.exit_code == 1, (result.output, result.exception)
        assert message in " ".join(result.output.lower().split())
        self.run_operation.assert_not_called()

    def test_without_inline_options_no_shortcuts_are_added(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yaml"
            source.write_text("run: {kind: job, container: {image: base:v1}}\n")

            op_spec = self.get_op_spec("-f", str(source))

        for field in ("container", "cmd", "env", "resources", "service"):
            assert getattr(op_spec, field) is None, field
        assert _compile(op_spec).run.kind == "job"

    def test_image_only_keeps_the_image_command(self):
        op_spec = self.get_op_spec("--image", "busybox:1.36")

        assert op_spec.run is None
        compiled = _compile(op_spec)
        assert compiled.run.kind == "job"
        assert compiled.run.container.image == "busybox:1.36"
        assert compiled.run.container.command is None
        assert compiled.run.container.args is None

    def test_repeated_options_keep_their_order(self):
        op_spec = self.get_op_spec(
            "--image",
            "nginx:1.27",
            "--cmd",
            "b",
            "--cmd",
            "a",
            "--port",
            "81",
            "--port",
            "80",
        )

        assert op_spec.cmd == ["b", "a"]
        assert op_spec.service.ports == [81, 80]
        compiled = _compile(op_spec)
        assert compiled.run.kind == "service"
        assert compiled.run.ports == [81, 80]
        assert compiled.run.container.args == ["set -e\nb\na"]

    def test_ports_accept_comma_separated_values(self):
        op_spec = self.get_op_spec(
            "--image", "nginx:1.27", "--port", "80", "--ports", "9999,8888"
        )

        assert op_spec.service.ports == [80, 9999, 8888]
        assert _compile(op_spec).run.ports == [80, 9999, 8888]
        for value in ("80,abc", "80,"):
            with self.subTest(value=value):
                self.assert_rejected(
                    "invalid port", "--image", "nginx:1.27", "--ports", value
                )

    def test_image_replaces_the_default_polyaxonfile(self):
        with temp_cwd():
            # Unreadable on purpose: `--image` must not read it.
            Path("polyaxonfile.yaml").write_text("run: [unclosed\n")

            op_spec = self.get_op_spec("--image", "busybox:1.36")

        assert op_spec.run is None
        assert op_spec.container.image == "busybox:1.36"

    def test_other_options_overlay_the_default_polyaxonfile(self):
        with temp_cwd():
            Path("polyaxonfile.yaml").write_text(
                "run: {kind: job, container: {image: base:v1}}\n"
            )

            op_spec = self.get_op_spec("--cpu", "2")
            assert op_spec.run.container.image == "base:v1"
            assert op_spec.resources == {"cpu": "2"}

            op_spec = self.get_op_spec("-P", "extra=1")
            assert op_spec.run.container.image == "base:v1"
            assert op_spec.resources is None

        with temp_cwd():
            op_spec = self.get_op_spec("--cmd", "echo hi")

        assert op_spec.run is None
        assert op_spec.cmd == ["echo hi"]

    def test_options_apply_after_the_files(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "base.yaml"
            base.write_text(
                "run: {kind: job, container: {image: base:v1}}\n"
                "cmd: [train]\n"
                "env: {A: base, B: base}\n"
                "resources: {cpu: 1, memory: 1Gi}\n"
            )
            override = Path(directory) / "override.yaml"
            override.write_text(
                "cmd: [tune]\nenv: {B: override}\nresources: {cpu: 2}\n"
            )

            op_spec = self.get_op_spec(
                "-f",
                str(base),
                "-f",
                str(override),
                "--image",
                "flag:v1",
                "--cmd",
                "evaluate",
                "--env",
                "A=flag",
                "--cpu",
                "3",
            )

        assert op_spec.cmd == ["evaluate"]
        assert op_spec.env == {"A": "flag", "B": "override"}
        assert op_spec.resources == {"cpu": "3", "memory": "1Gi"}
        container = _compile(op_spec).run.container
        assert container.image == "flag:v1"
        assert container.args == ["set -e\nevaluate"]

    def test_partial_options_override_only_their_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yaml"
            source.write_text(
                "run: {kind: job, container: {image: base:v1, command: [train]}}\n"
            )

            op_spec = self.get_op_spec("-f", str(source), "--env", "A=1")

        assert op_spec.env == {"A": "1"}
        assert op_spec.container is None
        container = _compile(op_spec).run.container
        assert container.image == "base:v1"
        assert container.command == ["train"]
        assert [(var.name, var.value) for var in container.env] == [("A", "1")]

    def test_options_follow_the_receiving_layer(self):
        job = "run: {kind: job, container: {image: base:v1}}\n"
        patch_image = "runPatch: {container: {image: patch:v1}}\n"
        cases = (
            # The layer's own runPatch applies after its shortcuts.
            ("same-layer runPatch", [job + patch_image], "patch:v1"),
            ("pre_merge layer", [job + "patchStrategy: pre_merge\n"], "base:v1"),
            ("post_merge layer", [job + "patchStrategy: post_merge\n"], "flag:v1"),
            ("wrapped component", ["kind: component\n" + job], "flag:v1"),
            ("later runPatch", ["kind: component\n" + job, patch_image], "patch:v1"),
        )
        with tempfile.TemporaryDirectory() as directory:
            for name, contents, image in cases:
                with self.subTest(name):
                    files = []
                    for index, content in enumerate(contents):
                        source = Path(directory) / "{}.yaml".format(index)
                        source.write_text(content)
                        files += ["-f", str(source)]

                    op_spec = self.get_op_spec(*files, "--image", "flag:v1")

                    assert _compile(op_spec).run.container.image == image

    @patch("polyaxon._config.spec.ConfigSpec.read_from_url")
    @patch("polyaxon._config.spec.ConfigSpec.read_from_custom_hub")
    def test_options_overlay_hub_url_and_python_sources(
        self, read_from_custom_hub, read_from_url
    ):
        read_from_custom_hub.return_value = {
            "kind": "component",
            "run": {"kind": "job", "container": {"image": "base:v1"}},
        }
        op_spec = self.get_op_spec("--hub", "component:1", "--image", "flag:v1")
        assert op_spec.kind == "operation"
        assert op_spec.component.run.container.image == "base:v1"
        assert _compile(op_spec).run.container.image == "flag:v1"

        # Not wrapped: the kindless document's own runPatch still applies last.
        read_from_url.return_value = {
            "run": {"kind": "job", "container": {"image": "base:v1"}},
            "runPatch": {"container": {"image": "patch:v1"}},
        }
        op_spec = self.get_op_spec(
            "--url", "https://example.com/job.yml", "--image", "flag:v1"
        )
        assert op_spec.kind is None
        assert op_spec.container.image == "flag:v1"
        assert _compile(op_spec).run.container.image == "patch:v1"

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "component.py"
            source.write_text(
                "from polyaxon.schemas import V1Component, V1Job\n"
                "from polyaxon._k8s.k8s_schemas import V1Container\n"
                "component = V1Component(\n"
                "    run=V1Job(container=V1Container(image='base:v1')),\n"
                ")\n"
            )
            op_spec = self.get_op_spec(
                "-f", "{}:component".format(source), "--image", "flag:v1"
            )
        assert op_spec.kind == "operation"
        assert _compile(op_spec).run.container.image == "flag:v1"

    def test_env_values_and_errors(self):
        op_spec = self.get_op_spec(
            "--image", "busybox:1.36", "--env", "TOKEN=a=b", "--env", "EMPTY="
        )
        assert op_spec.env == {"TOKEN": "a=b", "EMPTY": ""}

        for value in ("A", "=x"):
            with self.subTest(value=value):
                self.assert_rejected(
                    "invalid format for --env", "--image", "x", "--env", value
                )
        self.assert_rejected(
            "repeated env variable: 'a'",
            "--image",
            "x",
            "--env",
            "A=1",
            "--env",
            "A=2",
        )

    @patch("polyaxon._config.spec.ConfigSpec.read_from_custom_hub")
    def test_invalid_options_load_and_submit_nothing(self, read_from_custom_hub):
        for options in (["--cpu", "2..1"], ["--gpu", "x"], ["--cmd", ""]):
            with self.subTest(options=options):
                self.assert_rejected(
                    "invalid inline options", "--hub", "component:1", *options
                )
                read_from_custom_hub.assert_not_called()

    def test_sandbox_inline_service(self):
        op_spec = self.get_op_spec(
            "--sandbox", "--image", "python:3.12", "--port", "8080"
        )

        assert op_spec.service.ports == [8080]
        assert op_spec.plugins.sandbox is True
        compiled = _compile(op_spec)
        assert compiled.run.kind == "service"
        assert compiled.run.ports == [8080]
        assert compiled.plugins.sandbox is True

    def test_sandbox_without_a_source_is_a_service(self):
        with temp_cwd():
            op_spec = self.get_op_spec("--sandbox")

        assert op_spec.service is None
        assert op_spec.container is None
        compiled = _compile(op_spec)
        assert compiled.run.kind == "service"
        assert compiled.plugins.sandbox is True

    def test_sandbox_sources_without_a_runtime_are_services(self):
        with tempfile.TemporaryDirectory() as directory:
            plugins = Path(directory) / "plugins.yaml"
            plugins.write_text("plugins: {ssh: true}\n")
            image = Path(directory) / "image.yaml"
            image.write_text("container: {image: base:v1}\n")
            for args, service in (
                (["-f", str(plugins)], None),
                (["-f", str(image)], None),
                # Authored and inline ports are kept.
                (["-f", str(image), "--port", "8080"], {"ports": [8080]}),
            ):
                with self.subTest(args=args):
                    op_spec = self.get_op_spec(*args, "--sandbox")

                    source = json.loads(op_spec.to_source_json())
                    assert source.get("service") == service
                    compiled = _compile(op_spec)
                    assert compiled.run.kind == "service"
                    assert compiled.run.ports == (service or {}).get("ports")
                    assert compiled.plugins.sandbox is True
                    if args[1] == str(plugins):
                        assert compiled.plugins.ssh is True

    def test_sandbox_keeps_the_source_and_its_plugins(self):
        service = (
            "run: {kind: service, container: {image: base:v1}}\nplugins: {tmux: true}\n"
        )
        with temp_cwd():
            Path("polyaxonfile.yaml").write_text(service)
            Path("component.yaml").write_text("kind: component\n" + service)
            # The discovered file, then a wrapped component.
            for args in ([], ["-f", "component.yaml"]):
                with self.subTest(args=args):
                    op_spec = self.get_op_spec(*args, "--sandbox")

                    # Sourced documents get no service intent.
                    assert op_spec.service is None
                    compiled = _compile(op_spec)
                    assert compiled.run.kind == "service"
                    assert compiled.plugins.sandbox is True
                    assert compiled.plugins.tmux is True

    def test_sandbox_keeps_scheduled_services(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "service.yaml"
            source.write_text(
                "run: {kind: service, container: {image: base:v1}}\n"
                "schedule: {kind: interval, frequency: 60}\n"
            )

            op_spec = self.get_op_spec("-f", str(source), "--sandbox")

        compiled = _compile(op_spec)
        assert compiled.schedule.kind == "interval"
        assert compiled.plugins.sandbox is True

    def test_sandbox_rejections_submit_nothing(self):
        job = "run: {kind: job, container: {image: base:v1}}\n"
        service = "run: {kind: service, container: {image: base:v1}}\n"
        lr = "inputs: [{name: lr, type: float, isOptional: true, value: 0.1}]\n"
        kind_error = "plugins.sandbox is only supported on kind: service"
        cases = (
            ("job", [job], [], kind_error),
            ("job component", ["kind: component\n" + job], [], kind_error),
            # A component is wrapped first: its container shortcut is a job.
            (
                "component without a runtime",
                ["kind: component\ncontainer: {image: base:v1}\n"],
                [],
                kind_error,
            ),
            # The flag applies after the files: a later `sandbox: false` cannot
            # turn a job into a normal run.
            (
                "later file disables",
                [job, "plugins: {sandbox: false}\n"],
                [],
                kind_error,
            ),
            (
                "pre_merge keeps a disabled component",
                [
                    "kind: operation\n"
                    "patchStrategy: pre_merge\n"
                    "component:\n"
                    "  plugins: {sandbox: false}\n"
                    "  run: {kind: service, container: {image: base:v1}}\n"
                ],
                [],
                "disables plugins.sandbox",
            ),
            (
                "plugins reference",
                [service + "plugins: '{{ params.plugins }}'\n"],
                [],
                "need literal plugins",
            ),
            (
                "nested plugins reference",
                [
                    "kind: operation\n"
                    "component:\n"
                    "  plugins: '{{ params.plugins }}'\n"
                    "  run: {kind: service, container: {image: base:v1}}\n"
                ],
                [],
                "need literal plugins",
            ),
            (
                "authored matrix",
                [
                    service + lr + "matrix: {kind: grid, params: "
                    "{lr: {kind: choice, value: [0.1, 0.2]}}}\n"
                ],
                [],
                "do not support matrix",
            ),
            (
                "hparams",
                [service + lr],
                ["-HP", "lr=choice:[0.1,0.2]"],
                "do not support matrix",
            ),
        )
        with tempfile.TemporaryDirectory() as directory:
            for name, contents, options, message in cases:
                with self.subTest(name):
                    files = []
                    for index, content in enumerate(contents):
                        source = Path(directory) / "{}.yaml".format(index)
                        source.write_text(content)
                        files += ["-f", str(source)]

                    self.assert_rejected(message, *files, *options, "--sandbox")

    def test_sandbox_rejects_local_runs_before_reading_sources(self):
        with temp_cwd():
            # Unreadable on purpose: the local check comes first.
            Path("polyaxonfile.yaml").write_text("run: [unclosed\n")

            self.assert_rejected("sandboxes run on the cluster", "--sandbox", "--local")
