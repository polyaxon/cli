from copy import deepcopy
import json
from mock import MagicMock, mock, patch
from pathlib import Path
import pytest
import tempfile
from types import SimpleNamespace
import uuid

from clipped.compact.pydantic import ValidationError
from polyaxon import settings
from polyaxon._client.run import UPLOAD_SKIPPED, RunClient, _serialize_event_names
from polyaxon._flow.component.component import V1Component
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._flow.polyaxonfile import V1Polyaxonfile
from polyaxon._polyaxonfile import (
    OperationSpecification,
    check_polyaxonfile,
    read_polyaxonfile,
)
from polyaxon._schemas.lifecycle import (
    V1ProjectVersionKind,
    V1StatusCondition,
    V1Statuses,
)
from polyaxon._sdk.schemas.v1_list_runs_response import V1ListRunsResponse
from polyaxon._sdk.schemas.v1_project_version import V1ProjectVersion
from polyaxon._sdk.schemas.v1_run import V1Run
from polyaxon._sdk.schemas.v1_run_settings import V1RunSettings
from polyaxon._utils.test_utils import BaseTestCase, patch_settings
from polyaxon.exceptions import (
    PolyaxonClientException,
    PolyaxonfileError,
    PolyaxonValidationError,
)
from traceml.artifacts import V1RunArtifact


class SyncPolyaxonClientMock:
    is_async = False
    config = None

    def __init__(self):
        self.projects_v1 = MagicMock()
        self.runs_v1 = MagicMock()


@pytest.fixture
def upload_client():
    patch_settings()
    sdk_client = SyncPolyaxonClientMock()
    sdk_client.config = settings.CLIENT_CONFIG
    client = RunClient(
        owner="owner",
        project="project",
        run_uuid=uuid.uuid4().hex,
        client=sdk_client,
        manual_exceptions_handling=True,
    )
    client._run_data = V1Run(settings=V1RunSettings())
    return client


@pytest.mark.parametrize("mode", [None, "resolve-safe", "resolve-all", "skip"])
def test_upload_directory_symlink_archive_controls(
    upload_client, tmp_path, monkeypatch, mode
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "content.txt").write_text("content")
    (tmp_path / "link").symlink_to("content.txt")
    upload_client.upload_artifacts = MagicMock(return_value="uploaded")
    options = {"symlink_mode": mode} if mode else {}

    result = upload_client.upload_artifacts_dir(
        str(tmp_path), relative_to=str(tmp_path), symlink_report_limit=1, **options
    )

    assert result == "uploaded"
    kwargs = upload_client.upload_artifacts.call_args.kwargs
    assert kwargs["dereference"] == (mode in ("resolve-safe", "resolve-all"))
    assert kwargs["recursive"] is False
    assert kwargs["relative_to"] == str(tmp_path)
    assert (str(tmp_path / "link") in kwargs["files"]) == (
        mode in ("resolve-safe", "resolve-all")
    )


@pytest.mark.parametrize("mode", ["resolve-safe", "error"])
def test_upload_directory_symlink_preflight_prevents_post(
    upload_client, tmp_path, monkeypatch, mode
):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("external")
    (root / "link").symlink_to(outside)
    upload_client.store.upload = MagicMock()

    with pytest.raises(PolyaxonClientException):
        upload_client.upload_artifacts_dir(
            str(root),
            relative_to=str(tmp_path),
            symlink_mode=mode,
        )

    upload_client.store.upload.assert_not_called()
    upload_client.client.runs_v1.get_run.assert_not_called()


def test_upload_directory_without_links_needs_no_mode(
    upload_client, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    content = tmp_path / "content.txt"
    content.write_text("content")
    upload_client.upload_artifacts = MagicMock(return_value="uploaded")
    assert upload_client.upload_artifacts_dir(str(tmp_path)) == "uploaded"
    assert upload_client.upload_artifacts.call_args.kwargs["files"] == [str(content)]


@pytest.mark.parametrize("contents", ["links", "empty", "ignored", "missing"])
def test_upload_directory_empty_selection_skips_request(
    upload_client, tmp_path, monkeypatch, contents
):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "upload"
    if contents != "missing":
        root.mkdir()
    if contents == "links":
        target = tmp_path / "content.txt"
        target.write_text("content")
        (root / "link").symlink_to(target)
        (root / "broken-link").symlink_to("missing")
    elif contents == "ignored":
        (tmp_path / ".polyaxonignore").write_text("*.skip\n")
        (root / "content.skip").write_text("ignored")
    upload_client.upload_artifacts = MagicMock()

    result = upload_client.upload_artifacts_dir(str(root))

    assert result is (None if contents == "missing" else UPLOAD_SKIPPED)
    upload_client.upload_artifacts.assert_not_called()
    upload_client.client.runs_v1.get_run.assert_not_called()


@pytest.mark.parametrize("controls", [{}, {"dereference": True, "recursive": False}])
def test_upload_artifacts_forwards_archive_controls(upload_client, controls):
    upload_client._store = MagicMock()

    result = upload_client.upload_artifacts(
        ["content.txt"], ignore_agent_host=True, ignore_store=True, **controls
    )

    assert result is upload_client.store.upload_dir.return_value
    kwargs = upload_client.store.upload_dir.call_args.kwargs
    assert kwargs["files"] == ["content.txt"]
    assert kwargs["dereference"] == controls.get("dereference", False)
    assert kwargs["recursive"] == controls.get("recursive", True)


@pytest.mark.client_mark
class TestRunClient(BaseTestCase):
    """Test suite for RunClient with mocked REST client to prevent connection pool leaks"""

    def setUp(self):
        super().setUp()
        self.owner = "test-owner"
        self.project = "test-project"
        self.run_uuid = uuid.uuid4().hex
        self.run_uuid_2 = uuid.uuid4().hex

        # Mock the REST client to prevent urllib3 connection pool creation
        self.rest_patcher = patch("polyaxon._sdk.sync_client.rest.RESTClientObject")
        self.mock_rest = self.rest_patcher.start()

    def tearDown(self):
        """Clean up mocks"""
        self.rest_patcher.stop()
        super().tearDown()

    # Initialization Tests
    def test_run_client_initialization(self):
        """Test RunClient initialization with owner, project, and run_uuid"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        assert client.owner == self.owner
        assert client.project == self.project
        assert client.run_uuid == self.run_uuid

    def test_run_client_without_project_raises(self):
        """Test initialization without project raises exception"""
        with pytest.raises(PolyaxonClientException):
            RunClient(owner=self.owner, run_uuid=self.run_uuid)

    def test_build_runs_io_data_accepts_run_list(self):
        from types import SimpleNamespace

        runs = [
            SimpleNamespace(
                uuid="run-1",
                inputs={"learning_rate": 0.01},
                outputs={"loss": 0.2},
            )
        ]
        client = RunClient.__new__(RunClient)

        data = client._build_runs_io_data(runs)

        assert data == [
            {
                "uid": "run-1",
                "values": {"learning_rate": 0.01, "loss": 0.2},
            }
        ]

    def test_get_metrics_as_line_chart_uses_tidy_df(self):
        import sys
        from types import ModuleType
        from unittest.mock import MagicMock, patch

        tidy_df = object()
        line = MagicMock(return_value="chart")
        plotly = ModuleType("plotly")
        express = ModuleType("plotly.express")
        express.line = line
        plotly.express = express
        plotly_patch = patch.dict(
            sys.modules,
            {"plotly": plotly, "plotly.express": express},
        )
        plotly_patch.start()
        self.addCleanup(plotly_patch.stop)

        client = RunClient.__new__(RunClient)
        client.get_metrics_as_tidy_df = MagicMock(return_value=tidy_df)

        assert client.get_metrics_as_line_chart() == "chart"
        client.get_metrics_as_tidy_df.assert_called_once_with()
        line.assert_called_once_with(
            tidy_df,
            x="timestamp",
            y="metric",
            color="name",
        )

    def test_serialize_event_names(self):
        assert _serialize_event_names(["loss", "accuracy"]) == "loss,accuracy"
        event_names = {"loss", "accuracy"}
        assert _serialize_event_names(event_names) == ",".join(event_names)
        assert _serialize_event_names("loss,accuracy") == "loss,accuracy"

    def test_get_metrics_serializes_event_names(self):
        sdk_client = SyncPolyaxonClientMock()
        sdk_client.runs_v1.get_run_events.return_value = SimpleNamespace(data=[])
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
        )
        client.run_data.settings = V1RunSettings.model_construct(namespace="ns")
        client._use_agent_host = MagicMock()

        client.get_metrics(["loss", "accuracy"])

        assert sdk_client.runs_v1.get_run_events.call_args.kwargs["names"] == (
            "loss,accuracy"
        )

    # Basic Run Operations Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run")
    def test_refresh_data(self, mock_get):
        """Test fetching run data from API"""
        mock_run = V1Run(
            uuid=self.run_uuid,
            name="test-run",
            description="Test run",
        )
        mock_get.return_value = mock_run

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.refresh_data()

        assert mock_get.call_count == 1
        mock_get.assert_called_with(self.owner, self.project, self.run_uuid)
        assert client.run_data.name == "test-run"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_run(self, mock_create):
        """Test creating a new run (non-managed)"""
        mock_run = V1Run(
            uuid=self.run_uuid,
            name="new-run",
            description="A new run",
        )
        mock_create.return_value = mock_run

        client = RunClient(owner=self.owner, project=self.project)
        # Create a non-managed run (no content)
        result = client.create(name="new-run", description="A new run")

        assert mock_create.call_count == 1
        assert result.name == "new-run"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_shared_polyaxonfile_content(self, create_run):
        create_run.return_value = V1Run(uuid=self.run_uuid, name="shared")
        client = RunClient(
            owner=self.owner,
            project=self.project,
            manual_exceptions_handling=True,
        )
        for kind, model in (
            (None, V1Polyaxonfile),
            ("component", V1Component),
            ("operation", V1Operation),
        ):
            source = {
                "strictParams": True,
                "inputs": [{"name": "count", "type": "int"}],
                "params": {"count": 3},
                "run": {
                    "kind": "job",
                    "container": {
                        "image": "busybox:1.36",
                        "args": ["echo {{ count }}"],
                        "resources": {"limits": {"nvidia.com/gpu": 1}},
                    },
                },
            }
            if kind:
                source["kind"] = kind
            for content in (source, model.from_dict(source), json.dumps(source)):
                with self.subTest(kind=kind, content_type=type(content).__name__):
                    create_run.reset_mock()

                    client.create(
                        content=content,
                        name="shared",
                        tags=["native"],
                        meta_info={"source": "python"},
                        pipeline=self.run_uuid,
                        upstream="caller1",
                    )

                    create_run.assert_called_once()
                    body = create_run.call_args.kwargs["body"]
                    payload = client.client.sanitize_for_serialization(body)
                    assert isinstance(payload["content"], str)
                    submitted = json.loads(payload["content"])
                    assert "version" not in submitted
                    assert submitted.get("kind") == kind
                    assert "component" not in submitted
                    assert submitted["run"] == source["run"]
                    assert submitted["inputs"] == source["inputs"]
                    assert submitted["strictParams"] is True
                    if isinstance(content, str):
                        assert payload["content"] == content
                    else:
                        assert submitted["params"] == {"count": {"value": 3}}
                    if isinstance(content, V1Polyaxonfile):
                        assert content.version is None
                        assert "version" not in content.to_dict()
                    assert "version" not in source
                    assert source["params"] == {"count": 3}
                    assert payload["name"] == "shared"
                    assert payload["tags"] == ["native"]
                    assert payload["meta_info"] == {"source": "python"}
                    assert payload["pipeline"] == self.run_uuid
                    assert payload["upstream"] == "caller1"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_preserves_explicit_nulls_in_nested_content(self, create_run):
        create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(owner=self.owner, project=self.project)
        for kind, model in (
            (None, V1Polyaxonfile),
            ("component", V1Component),
            ("operation", V1Operation),
        ):
            source = {
                "component": {
                    "component": {
                        "run": {
                            "kind": "job",
                            "container": {"image": "busybox:1.36"},
                        },
                    },
                    "run": None,
                    "termination": None,
                },
                "run": None,
                "runPatch": None,
                "queue": None,
            }
            if kind:
                source["kind"] = kind
            for content in (source, model.from_dict(source), json.dumps(source)):
                with self.subTest(kind=kind, content_type=type(content).__name__):
                    create_run.reset_mock()

                    client.create(content=content)

                    create_run.assert_called_once()
                    body = create_run.call_args.kwargs["body"]
                    payload = client.client.sanitize_for_serialization(body)
                    assert json.loads(payload["content"]) == source
                    assert "version" not in source
                    if isinstance(content, V1Polyaxonfile):
                        assert "run" not in content.to_dict()
                        assert "run" not in content.component.to_dict()

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_preserves_explicit_schema_version(self, create_run):
        create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(owner=self.owner, project=self.project)
        for version in (0.4, 1.1):
            with self.subTest(version=version):
                content = V1Operation(
                    version=version,
                    component=V1Component(
                        run={"kind": "job", "container": {"image": "busybox:1.36"}}
                    ),
                )

                client.create(content=content)

                submitted = json.loads(create_run.call_args.kwargs["body"].content)
                assert submitted["version"] == version
                assert content.version == version

    def test_rerun_shared_and_legacy_content_preserves_payload(self):
        sdk_client = SyncPolyaxonClientMock()
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
            manual_exceptions_handling=True,
        )
        runtime = {
            "kind": "job",
            "container": {
                "image": "busybox:1.36",
                "resources": {"limits": {"nvidia.com/gpu": 1}},
            },
        }
        for model, source in (
            (
                V1Polyaxonfile,
                {"params": {"count": {"value": 3}}, "run": runtime},
            ),
            (
                V1Operation,
                {
                    "version": 1.1,
                    "kind": "operation",
                    "params": {"count": {"value": 3}},
                    "component": {"kind": "component", "run": runtime},
                    "runPatch": {"container": {"image": "debug:v2"}},
                },
            ),
        ):
            for content in (source, model.from_dict(source), json.dumps(source)):
                for action, endpoint, options in (
                    ("restart", "restart_run", {}),
                    (
                        "restart",
                        "copy_run",
                        {
                            "copy": True,
                            "copy_dirs": ["checkpoints"],
                            "copy_files": ["model.bin"],
                        },
                    ),
                    ("resume", "resume_run", {}),
                ):
                    for recompile in (False, True):
                        with self.subTest(
                            model=model.__name__,
                            content_type=type(content).__name__,
                            endpoint=endpoint,
                            recompile=recompile,
                        ):
                            sdk_client.runs_v1.reset_mock()
                            request = getattr(sdk_client.runs_v1, endpoint)
                            response = V1Run(uuid=self.run_uuid_2)
                            request.return_value = response

                            result = getattr(client, action)(
                                content=content,
                                recompile=recompile,
                                name="rerun",
                                description="rerun description",
                                tags=["native", "rerun"],
                                **options,
                            )

                            assert result is response
                            request.assert_called_once()
                            assert request.call_args.args == (
                                self.owner,
                                self.project,
                                self.run_uuid,
                            )
                            body = request.call_args.kwargs["body"]
                            assert isinstance(body.content, str)
                            submitted = json.loads(body.content)
                            assert submitted.get("version") == source.get("version")
                            assert ("version" in submitted) == ("version" in source)
                            assert submitted.get("kind") == source.get("kind")
                            assert submitted["params"] == source["params"]
                            if "component" in source:
                                assert submitted["component"] == source["component"]
                                assert submitted["runPatch"]["container"] == {
                                    "image": "debug:v2"
                                }
                            else:
                                assert "component" not in submitted
                                assert submitted["run"] == runtime
                            if isinstance(content, str):
                                assert body.content == content
                            assert body.name == "rerun"
                            assert body.description == "rerun description"
                            assert body.tags == ["native", "rerun"]
                            metadata = {}
                            if endpoint == "copy_run":
                                metadata["copy_artifacts"] = {
                                    "dirs": ["{}/checkpoints".format(self.run_uuid)],
                                    "files": ["{}/model.bin".format(self.run_uuid)],
                                }
                            if recompile:
                                metadata["recompile"] = True
                            assert body.meta_info == (metadata or None)
                            assert source["params"] == {"count": {"value": 3}}
                            assert runtime["container"]["image"] == "busybox:1.36"

    def test_rerun_without_content_keeps_empty_payload(self):
        sdk_client = SyncPolyaxonClientMock()
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
        )
        for action, endpoint, options in (
            ("restart", "restart_run", {}),
            ("restart", "copy_run", {"copy": True}),
            ("resume", "resume_run", {}),
        ):
            with self.subTest(endpoint=endpoint):
                request = getattr(sdk_client.runs_v1, endpoint)
                request.return_value = V1Run(uuid=self.run_uuid_2)

                result = getattr(client, action)(**options)

                assert result is request.return_value
                request.assert_called_once()
                body = request.call_args.kwargs["body"]
                assert body.content is None
                assert body.meta_info is None

    def test_shortcut_content_keeps_authored_source_on_create_and_rerun(self):
        sdk_client = SyncPolyaxonClientMock()
        sdk_client.runs_v1.create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
            manual_exceptions_handling=True,
        )
        container = {"image": "busybox:1.36"}
        for model, source in (
            (
                V1Polyaxonfile,
                {
                    "container": container,
                    "cmd": ["cd /tmp", "echo ok"],
                    "env": {"LEVEL": "debug", "EMPTY": ""},
                    "resources": {"cpu": "1..2", "gpu": 1},
                    "service": None,
                    "volumes": [],
                },
            ),
            (
                V1Operation,
                {
                    "kind": "operation",
                    "container": {"image": "local:v1"},
                    "env": {"LEVEL": "info"},
                    "component": {
                        "kind": "component",
                        "container": container,
                        "env": {},
                        "sidecars": None,
                    },
                },
            ),
        ):
            for content in (source, model.from_dict(source), json.dumps(source)):
                for action, endpoint, options in (
                    ("create", "create_run", {}),
                    ("create", "create_run", {"image": "busybox:1.37"}),
                    ("restart", "restart_run", {}),
                    ("restart", "copy_run", {"copy": True}),
                    ("resume", "resume_run", {}),
                ):
                    with self.subTest(
                        model=model.__name__,
                        content_type=type(content).__name__,
                        endpoint=endpoint,
                        options=options,
                    ):
                        request = getattr(sdk_client.runs_v1, endpoint)
                        request.reset_mock()
                        pristine = deepcopy(content)

                        getattr(client, action)(content=content, **options)

                        request.assert_called_once()
                        body = request.call_args.kwargs["body"]
                        expected = source
                        if "image" in options:
                            # The shortcut argument is the final overlay.
                            expected = {
                                **source,
                                "container": {"image": "busybox:1.37"},
                            }
                        assert json.loads(body.content) == expected
                        if isinstance(content, str) and expected is source:
                            assert body.content == content
                        assert content == pristine
                        layer, before = content, pristine
                        while isinstance(layer, V1Polyaxonfile):
                            assert layer.model_fields_set == before.model_fields_set
                            layer, before = layer.component, before.component

    def get_shortcut_client(self):
        sdk_client = SyncPolyaxonClientMock()
        sdk_client.runs_v1.create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(
            owner=self.owner,
            project=self.project,
            client=sdk_client,
            manual_exceptions_handling=True,
        )
        return client, sdk_client.runs_v1.create_run

    def test_create_shortcuts_without_content_are_the_source(self):
        client, create_run = self.get_shortcut_client()
        for options, expected in (
            # Empty and zero values are authored values.
            (
                {"env": {}, "ports": [], "gpu": 0},
                {"env": {}, "service": {"ports": []}, "resources": {"gpu": 0}},
            ),
            (
                {
                    "image": "busybox:1.36",
                    "cmd": ['echo "$MESSAGE"'],
                    "env": {"MESSAGE": "hello"},
                    "cpu": "500m..1",
                    "memory": "512Mi..1Gi",
                },
                {
                    "container": {"image": "busybox:1.36"},
                    "cmd": ['echo "$MESSAGE"'],
                    "env": {"MESSAGE": "hello"},
                    "resources": {"cpu": "500m..1", "memory": "512Mi..1Gi"},
                },
            ),
        ):
            with self.subTest(options=options):
                create_run.reset_mock()

                client.create(**options)

                body = create_run.call_args.kwargs["body"]
                assert json.loads(body.content) == expected
                assert body.is_managed is None

    def test_create_shortcuts_follow_the_cli_layering(self):
        client, create_run = self.get_shortcut_client()
        run = {"kind": "job", "container": {"image": "busybox:1.36"}}
        run_patch = {"container": {"image": "busybox:1.35"}}
        with tempfile.TemporaryDirectory() as directory:
            # A component is wrapped first, so the outer shortcut beats its runPatch;
            # otherwise the shortcut joins the content layer and its runPatch wins.
            for source, image in (
                ({"run": run, "runPatch": run_patch}, "busybox:1.35"),
                (
                    {"kind": "component", "run": run, "runPatch": run_patch},
                    "busybox:1.37",
                ),
                (
                    {
                        "kind": "operation",
                        "runPatch": run_patch,
                        "component": {"run": run},
                    },
                    "busybox:1.35",
                ),
            ):
                with self.subTest(kind=source.get("kind")):
                    path = Path(directory) / "polyaxonfile.json"
                    path.write_text(json.dumps(source))
                    create_run.reset_mock()

                    client.create(content=source, image="busybox:1.37")

                    submitted = json.loads(create_run.call_args.kwargs["body"].content)
                    cli = check_polyaxonfile(
                        polyaxonfile=str(path),
                        shortcuts={"container": {"image": "busybox:1.37"}},
                        is_cli=False,
                    )
                    assert submitted == json.loads(cli.to_source_json())
                    compiled = OperationSpecification.compile_operation(
                        read_polyaxonfile(submitted)
                    )
                    assert compiled.run.container.image == image

        # The inherited job of a component rejects the service shortcut at compilation.
        create_run.reset_mock()
        client.create(
            content={"kind": "component", "container": {"image": "busybox:1.36"}},
            ports=[8080],
        )
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        with self.assertRaises(PolyaxonValidationError):
            OperationSpecification.compile_operation(read_polyaxonfile(submitted))

    def test_create_shortcut_string_content_is_a_document(self):
        client, create_run = self.get_shortcut_client()

        client.create(content="cmd: python train.py\n", image="python:3.12")

        assert json.loads(create_run.call_args.kwargs["body"].content) == {
            "cmd": "python train.py",
            "container": {"image": "python:3.12"},
        }
        create_run.reset_mock()
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "imported"
            module = Path(directory) / "polyaxonfile.py"
            module.write_text(
                "from pathlib import Path\nPath({!r}).touch()\n".format(str(marker))
            )
            # Only mappings are content; a path is never read or imported.
            for content in (str(module), "null", "[]", "1", "text"):
                with self.subTest(content=content):
                    with self.assertRaises(PolyaxonClientException):
                        client.create(content=content, image="python:3.12")
            # Shortcuts are validated before the content is parsed.
            with self.assertRaises(ValidationError):
                client.create(content=str(module), env={"COUNT": 1})
            assert not marker.exists()
        create_run.assert_not_called()

    @mock.patch("polyaxon._config.spec.ConfigSpec.read_from_url")
    def test_create_from_invalid_shortcuts_fail_before_reading(self, read_from_url):
        client, create_run = self.get_shortcut_client()
        for method, source in (
            ("create_from_polyaxonfile", "missing.yaml"),
            ("create_from_url", "https://example.com/polyaxonfile.yaml"),
            ("create_from_hub", "component:v1"),
        ):
            with self.subTest(method=method):
                with self.assertRaises(PolyaxonfileError) as error:
                    getattr(client, method)(source, env={"COUNT": 1})
                assert "Invalid inline options." in str(error.exception)
        read_from_url.assert_not_called()
        create_run.assert_not_called()

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_from_file_applies_shortcuts_after_the_file(self, create_run):
        create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(
            owner=self.owner,
            project=self.project,
            manual_exceptions_handling=True,
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yml"
            source.write_text("container: {image: busybox:1.36}\n")

            client.create_from_polyaxonfile(
                str(source), image="nginx:1.27", ports=[8080]
            )

        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert submitted == {
            "container": {"image": "nginx:1.27"},
            "service": {"ports": [8080]},
        }
        compiled = OperationSpecification.compile_operation(
            read_polyaxonfile(submitted)
        )
        assert compiled.run.kind == "service"
        assert compiled.run.container.image == "nginx:1.27"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    def test_create_from_shared_file_submits_native_content(self, create_run):
        create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(
            owner=self.owner,
            project=self.project,
            manual_exceptions_handling=True,
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "job.yml"
            source.write_text(
                "inputs: [{name: count, type: int}]\n"
                "params: {count: 1}\n"
                "run: {kind: job, container: {image: busybox:1.36}}\n"
            )

            client.create_from_polyaxonfile(str(source), params={"count": 3})

        create_run.assert_called_once()
        submitted = json.loads(create_run.call_args.kwargs["body"].content)
        assert "component" not in submitted
        assert submitted["run"]["container"]["image"] == "busybox:1.36"
        assert submitted["params"] == {"count": {"value": 3}}

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run")
    @mock.patch("polyaxon._sdk.api.projects_v1_api.ProjectsV1Api.get_version")
    def test_create_from_shared_hub_entry_keeps_reference_and_content(
        self, get_version, create_run
    ):
        create_run.return_value = V1Run(uuid=self.run_uuid)
        client = RunClient(
            owner=self.owner,
            project=self.project,
            manual_exceptions_handling=True,
        )
        for kind in (None, "component", "operation"):
            with self.subTest(kind=kind):
                create_run.reset_mock()
                get_version.reset_mock()
                source = {
                    "inputs": [{"name": "count", "type": "int"}],
                    "params": {"count": 1},
                    "run": {
                        "kind": "job",
                        "container": {"image": "busybox:1.36"},
                    },
                }
                if kind:
                    source["kind"] = kind
                get_version.return_value = V1ProjectVersion(
                    name="v1", kind="component", content=json.dumps(source)
                )

                client.create_from_hub("owner/echo:v1", params={"count": 3})

                get_version.assert_called_once()
                create_run.assert_called_once()
                submitted = json.loads(create_run.call_args.kwargs["body"].content)
                assert submitted["hubRef"] == "owner/echo:v1"
                assert submitted["params"] == {"count": {"value": 3}}
                assert submitted["component"]["params"] == {"count": {"value": 1}}
                assert submitted["component"]["run"] == source["run"]

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_update_run(self, mock_patch):
        """Test updating a run"""
        update_data = {"description": "Updated description"}
        mock_run = V1Run(
            uuid=self.run_uuid,
            description="Updated description",
        )
        mock_patch.return_value = mock_run

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        result = client.update(update_data)

        assert mock_patch.call_count == 1
        assert result.description == "Updated description"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.delete_run")
    def test_delete_run(self, mock_delete):
        """Test deleting a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.delete()

        assert mock_delete.call_count == 1
        mock_delete.assert_called_with(self.owner, self.project, self.run_uuid)

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.transfer_run")
    def test_transfer_run(self, mock_transfer):
        """Test transferring a run to another project"""
        to_project = "destination-project"

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.transfer(to_project)

        assert mock_transfer.call_count == 1
        call_args = mock_transfer.call_args
        assert call_args[1]["body"]["project"] == to_project

    def test_promote_versions_use_injected_client(self):
        sdk_client = SyncPolyaxonClientMock()
        sdk_client.projects_v1.get_version.side_effect = AttributeError("missing")
        sdk_client.projects_v1.create_version.return_value = (
            V1ProjectVersion.model_construct(name="v1")
        )
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
        )

        model_version = client.promote_to_model_version("model-v1")
        artifact_version = client.promote_to_artifact_version("artifact-v1")

        assert model_version.name == "v1"
        assert artifact_version.name == "v1"
        assert sdk_client.projects_v1.create_version.call_count == 2
        model_call, artifact_call = sdk_client.projects_v1.create_version.call_args_list
        assert model_call[0] == (
            self.owner,
            self.project,
            V1ProjectVersionKind.MODEL,
        )
        assert model_call[1]["body"].run == self.run_uuid
        assert artifact_call[0] == (
            self.owner,
            self.project,
            V1ProjectVersionKind.ARTIFACT,
        )
        assert artifact_call[1]["body"].run == self.run_uuid

    # Metadata Operations Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_set_name(self, mock_patch):
        """Test setting run name"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.set_name("new-run-name")

        assert mock_patch.call_count == 1
        assert client.run_data.name == "new-run-name"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_set_description(self, mock_patch):
        """Test setting run description"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.set_description("New description")

        assert mock_patch.call_count == 1
        assert client.run_data.description == "New description"

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_log_tags(self, mock_patch):
        """Test logging tags to a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        assert client.run_data.tags is None

        client.log_tags(["foo", "bar"])

        assert mock_patch.call_count == 1
        assert client.run_data.tags == ["foo", "bar"]

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_log_tags_with_reset(self, mock_patch):
        """Test resetting tags on a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.run_data.tags = ["old-tag"]

        client.log_tags(["new-tag"], reset=True)

        assert client.run_data.tags == ["new-tag"]

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_log_meta(self, mock_patch):
        """Test logging metadata to a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )

        client.log_meta(foo="bar", baz=123)

        assert mock_patch.call_count == 1
        assert client.run_data.meta_info["foo"] == "bar"
        assert client.run_data.meta_info["baz"] == 123

    # Inputs/Outputs Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_log_inputs(self, mock_patch):
        """Test logging inputs to a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )

        client.log_inputs(learning_rate=0.01, batch_size=32)

        assert mock_patch.call_count == 1
        assert client.run_data.inputs["learning_rate"] == 0.01
        assert client.run_data.inputs["batch_size"] == 32

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.patch_run")
    def test_log_outputs(self, mock_patch):
        """Test logging outputs to a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )

        client.log_outputs(accuracy=0.95, loss=0.05)

        assert mock_patch.call_count == 1
        assert client.run_data.outputs["accuracy"] == 0.95
        assert client.run_data.outputs["loss"] == 0.05

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run")
    def test_get_inputs(self, mock_get):
        """Test getting run inputs"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.run_data.inputs = {"learning_rate": 0.01, "batch_size": 32}

        inputs = client.get_inputs()

        assert inputs == {"learning_rate": 0.01, "batch_size": 32}
        # refresh_data should not be called since inputs are set
        assert mock_get.call_count == 0

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run")
    def test_get_outputs(self, mock_get):
        """Test getting run outputs"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        # Set inputs to prevent refresh_data from being called
        client.run_data.inputs = {"some": "input"}
        client.run_data.outputs = {"accuracy": 0.95, "loss": 0.05}

        outputs = client.get_outputs()

        assert outputs == {"accuracy": 0.95, "loss": 0.05}
        # refresh_data should not be called since inputs are set
        assert mock_get.call_count == 0

    # Status Operations Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_status")
    def test_log_status(self, mock_create_status):
        """Test logging a status to a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )

        client.log_status(
            status=V1Statuses.RUNNING,
            reason="JobRunning",
            message="Run is in progress",
        )

        assert mock_create_status.call_count == 1
        call_args = mock_create_status.call_args
        # Access condition as an object attribute, not a dict
        assert call_args[1]["body"]["condition"].type == V1Statuses.RUNNING
        assert call_args[1]["async_req"] is True

        client.log_status(status=V1Statuses.SUCCEEDED, async_req=False)
        assert mock_create_status.call_args[1]["async_req"] is False

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_statuses")
    def test_get_statuses(self, mock_get_statuses):
        """Test getting run statuses"""
        mock_condition = V1StatusCondition(
            type=V1Statuses.RUNNING,
            status=True,
            reason="JobRunning",
        )
        mock_response = MagicMock()
        mock_response.status = V1Statuses.RUNNING
        mock_response.status_conditions = [mock_condition]
        mock_get_statuses.return_value = mock_response

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        status, conditions = client.get_statuses()

        assert mock_get_statuses.call_count == 1
        assert status == V1Statuses.RUNNING
        assert len(conditions) == 1
        assert conditions[0].type == V1Statuses.RUNNING

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.approve_run")
    def test_approve(self, mock_approve):
        """Test approving a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.approve()

        assert mock_approve.call_count == 1
        mock_approve.assert_called_with(self.owner, self.project, self.run_uuid)

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.skip_run")
    def test_skip(self, mock_skip):
        """Test skipping a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.skip()

        assert mock_skip.call_count == 1
        mock_skip.assert_called_with(self.owner, self.project, self.run_uuid)

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.invalidate_run")
    def test_invalidate(self, mock_invalidate):
        """Test invalidating a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.invalidate()

        assert mock_invalidate.call_count == 1
        mock_invalidate.assert_called_with(self.owner, self.project, self.run_uuid)

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.stop_run")
    def test_stop(self, mock_stop):
        """Test stopping a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.stop()

        assert mock_stop.call_count == 1
        mock_stop.assert_called_with(self.owner, self.project, self.run_uuid)

    # Lifecycle Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_status")
    def test_start(self, mock_create_status):
        """Test starting a run"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.start()

        assert mock_create_status.call_count == 1
        call_args = mock_create_status.call_args
        # Access condition as an object attribute
        assert call_args[1]["body"]["condition"].type == V1Statuses.RUNNING

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_status")
    def test_log_succeeded(self, mock_create_status):
        """Test logging run as succeeded"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_succeeded()

        assert mock_create_status.call_count == 1
        call_args = mock_create_status.call_args
        # Access condition as an object attribute
        assert call_args[1]["body"]["condition"].type == V1Statuses.SUCCEEDED

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_status")
    def test_log_stopped(self, mock_create_status):
        """Test logging run as stopped"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_stopped()

        assert mock_create_status.call_count == 1
        call_args = mock_create_status.call_args
        # Access condition as an object attribute
        assert call_args[1]["body"]["condition"].type == V1Statuses.STOPPED

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_status")
    def test_log_failed(self, mock_create_status):
        """Test logging run as failed"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_failed(reason="Error", message="Something went wrong")

        assert mock_create_status.call_count == 1
        call_args = mock_create_status.call_args
        # Access condition as an object attribute
        assert call_args[1]["body"]["condition"].type == V1Statuses.FAILED
        assert call_args[1]["body"]["condition"].reason == "Error"

    # Artifact Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.get_run_artifacts_lineage")
    def test_get_artifacts_lineage(self, mock_get):
        """Test getting artifacts lineage for a run"""
        mock_artifact = V1RunArtifact(name="model.pkl", kind="model", path="models/")
        mock_response = MagicMock()
        mock_response.results = [mock_artifact]
        mock_get.return_value = mock_response

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        result = client.get_artifacts_lineage()

        assert mock_get.call_count == 1
        assert len(result.results) == 1
        assert result.results[0].name == "model.pkl"

    @patch.object(RunClient, "_use_agent_host")
    @patch.object(RunClient, "refresh_data")
    @patch.object(RunClient, "download_artifacts")
    def test_download_artifact_for_lineage_without_untar(self, download_artifacts, *_):
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        for kind, path, extra in [
            ("model", "models/model.tar.gz", {"check_path": True}),
            ("data", "data/train.tar.gz", {"check_path": True}),
            ("dir", "outputs", {}),
        ]:
            download_artifacts.reset_mock()
            lineage = V1RunArtifact(name="model", kind=kind, path=path)

            client.download_artifact_for_lineage(
                lineage, path_to="/tmp/downloads", untar=False
            )

            download_artifacts.assert_called_once_with(
                path=path, path_to="/tmp/downloads", untar=False, **extra
            )

    @patch.object(RunClient, "log_outputs")
    @patch.object(RunClient, "log_artifact_lineage")
    def test_sync_events_summaries_skips_unreadable_files(
        self, log_lineage, log_outputs
    ):
        """A metric file without a `metric` column does not block the others"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        with tempfile.TemporaryDirectory() as directory:
            events_path = Path(directory) / self.run_uuid / "events"
            metric_path = events_path / "metric"
            metric_path.mkdir(parents=True)
            (metric_path / "loss.plx").write_text(
                "step|timestamp|metric"
                "\n1|2026-11-09T10:00:00+00:00|0.5"
                "\n2|2026-11-09T10:00:01+00:00|0.3"
            )
            (metric_path / "bad.plx").write_text(
                "step|timestamp|garbled\n1|2026-11-09T10:00:00+00:00|0.1"
            )

            client._sync_events_summaries(last_check=None, events_path=str(events_path))

        (summaries,) = log_lineage.call_args.args
        assert [(s.name, s.path) for s in summaries] == [
            ("loss", "events/metric/loss.plx")
        ]
        log_outputs.assert_called_once_with(loss=0.3)

    # List Operations Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.list_runs")
    def test_list_runs(self, mock_list):
        """Test listing runs in a project"""
        mock_run = V1Run(uuid=self.run_uuid_2, name="test-run")
        mock_response = V1ListRunsResponse(results=[mock_run])
        mock_list.return_value = mock_response

        client = RunClient(owner=self.owner, project=self.project)
        result = client.list(query="status:running", limit=20)

        assert mock_list.call_count == 1
        mock_list.assert_called_with(
            self.owner, self.project, limit=20, query="status:running"
        )
        assert len(result.results) == 1

    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.list_runs")
    def test_list_children(self, mock_list):
        """Test listing children runs"""
        mock_run = V1Run(uuid=self.run_uuid_2, name="child-run")
        mock_response = V1ListRunsResponse(results=[mock_run])
        mock_list.return_value = mock_response

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        result = client.list_children(limit=10)

        assert mock_list.call_count == 1
        call_args = mock_list.call_args
        # Should query for children of this run
        assert "pipeline" in call_args[1]["query"]

    # Code Reference Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_artifacts_lineage")
    def test_log_code_ref(self, mock_create_lineage):
        """Test logging code reference"""
        code_ref = {
            "commit": "abc123",
            "branch": "main",
            "url": "https://github.com/org/repo",
        }

        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_code_ref(code_ref)

        assert mock_create_lineage.call_count == 1

    # Data Reference Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_artifacts_lineage")
    def test_log_data_ref(self, mock_create_lineage):
        """Test logging data reference"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_data_ref(
            name="training-data",
            path="s3://bucket/data",
        )

        assert mock_create_lineage.call_count == 1

    # Model Reference Tests
    @mock.patch("polyaxon._sdk.api.runs_v1_api.RunsV1Api.create_run_artifacts_lineage")
    def test_log_model_ref(self, mock_create_lineage):
        """Test logging model reference"""
        client = RunClient(
            owner=self.owner, project=self.project, run_uuid=self.run_uuid
        )
        client.log_model_ref(
            path="models/model.pkl",
            name="my-model",
            framework="pytorch",
        )

        assert mock_create_lineage.call_count == 1

    @mock.patch("polyaxon._client.transport.ws_client.websocket_call")
    def test_shell_preserves_sequence_command(self, websocket_call):
        sdk_client = SyncPolyaxonClientMock()
        sdk_client.config = SimpleNamespace(
            host="http://localhost",
            sdk_config=None,
            is_offline=None,
            no_op=None,
            get_full_headers=MagicMock(return_value={}),
        )
        client = RunClient(
            owner=self.owner,
            project=self.project,
            run_uuid=self.run_uuid,
            client=sdk_client,
        )
        client.run_data.settings = V1RunSettings(namespace="ns")

        client.shell(
            command=["sh", "-lc", "echo hi"],
            pod="pod-1",
            container="main",
            stdin=False,
            tty=False,
        )

        query_params = websocket_call.call_args.kwargs["query_params"]
        assert ("command", ["sh", "-lc", "echo hi"]) in query_params
        assert ("stdin", False) in query_params
        assert ("tty", False) in query_params
