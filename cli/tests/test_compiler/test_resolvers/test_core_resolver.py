import pytest
import tempfile

from polyaxon import settings
from polyaxon._auxiliaries import (
    get_default_init_container,
    get_default_sidecar_container,
)
from polyaxon._compiler.resolver import BaseResolver
from polyaxon._connections import (
    V1BucketConnection,
    V1Connection,
    V1ConnectionKind,
    V1ConnectionResource,
)
from polyaxon._flow.operations.compiled_operation import V1CompiledOperation
from polyaxon._flow.run.enums import V1RunKind
from polyaxon._managers.agent import AgentConfigManager
from polyaxon._polyaxonfile import (
    CompiledOperationSpecification,
    OperationSpecification,
)
from polyaxon._polyaxonfile.specs import kinds
from polyaxon._schemas.agent import AgentConfig
from polyaxon._utils.test_utils import BaseTestCase
from polyaxon.exceptions import PolyaxonCompilerError


@pytest.mark.compiler_mark
class TestResolver(BaseTestCase):
    def setUp(self):
        super().setUp()
        self.compiled_operation = V1CompiledOperation.read(
            {
                "version": 1.1,
                "kind": kinds.COMPILED_OPERATION,
                "plugins": {
                    "auth": False,
                    "shm": False,
                    "collectLogs": False,
                    "collectArtifacts": False,
                    "collectResources": False,
                },
                "run": {"kind": V1RunKind.JOB, "container": {"image": "test"}},
            }
        )

    def test_core_resolver_instance(self):
        resolver = BaseResolver(
            run=None,
            compiled_operation=self.compiled_operation,
            owner_name="user",
            project_name="p1",
            project_uuid=None,
            run_name="j1",
            run_uuid=None,
            run_path="test",
            params=None,
        )

        assert resolver.project_uuid == resolver.project_name
        assert resolver.run_uuid == resolver.run_name

        resolver = BaseResolver(
            run=None,
            compiled_operation=self.compiled_operation,
            owner_name="user",
            project_name="p1",
            run_name="j1",
            run_path="test",
            project_uuid="some_uuid",
            run_uuid="some_uuid",
            params=None,
        )
        assert resolver.project_uuid != resolver.project_name
        assert resolver.run_uuid != resolver.run_name

    def test_resolve_connections_with_no_config(self):
        settings.AGENT_CONFIG = None
        resolver = BaseResolver(
            run=None,
            compiled_operation=self.compiled_operation,
            owner_name="user",
            project_name="p1",
            project_uuid=None,
            run_name="j1",
            run_uuid=None,
            run_path="test",
            params=None,
        )
        with self.assertRaises(PolyaxonCompilerError):
            resolver.resolve_agent_environment()

    def test_resolve_without_compiled_operation(self):
        with self.assertRaises(PolyaxonCompilerError):
            BaseResolver(
                run=None,
                compiled_operation=None,
                owner_name="user",
                project_name="p1",
                project_uuid=None,
                run_name="j1",
                run_uuid=None,
                run_path="test",
                params=None,
            )

    def test_resolve_connections_with_invalid_config(self):
        fpath = tempfile.mkdtemp()
        AgentConfigManager.CONFIG_PATH = fpath
        secret1 = V1ConnectionResource(
            name="secret1",
            is_requested=True,
        )
        secret2 = V1ConnectionResource(
            name="secret2",
            is_requested=True,
        )
        connection1 = V1Connection(
            name="test_s3",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3//:foo"),
            secret=secret1,
        )
        connection2 = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.GCS,
            schema_=V1BucketConnection(bucket="gcs//:foo"),
            secret=secret1,
        )
        connection3 = V1Connection(
            name="test_wasb",
            kind=V1ConnectionKind.WASB,
            schema_=V1BucketConnection(bucket="wasbs//:foo"),
            secret=secret2,
        )
        settings.AGENT_CONFIG = AgentConfig(
            namespace="foo",
            artifacts_store=connection1,
            connections=[connection2, connection3],
        )

        resolver = BaseResolver(
            run=None,
            compiled_operation=self.compiled_operation,
            owner_name="user",
            project_name="p1",
            project_uuid=None,
            run_name="j1",
            run_uuid=None,
            run_path="test",
            params=None,
        )
        resolver.resolve_agent_environment()
        assert resolver.namespace == "foo"
        assert {k: v.to_dict() for k, v in resolver.connection_by_names.items()} == {
            connection1.name: connection1.to_dict()
        }
        assert resolver.artifacts_store.to_dict() == connection1.to_dict()
        assert [s.to_dict() for s in resolver.secrets] == [
            secret1.to_dict(),
            secret2.to_dict(),
        ]
        assert resolver.polyaxon_sidecar == get_default_sidecar_container()
        assert resolver.polyaxon_init == get_default_init_container()

        # Add run spec to resolve connections
        compiled_operation = V1CompiledOperation.read(
            {
                "version": 1.1,
                "kind": kinds.COMPILED_OPERATION,
                "plugins": {
                    "auth": False,
                    "shm": False,
                    "collectLogs": False,
                    "collectArtifacts": False,
                    "collectResources": False,
                },
                "run": {
                    "kind": V1RunKind.JOB,
                    "container": {"image": "test"},
                    "connections": {connection3.name},
                },
            }
        )
        resolver = BaseResolver(
            run=None,
            compiled_operation=compiled_operation,
            owner_name="user",
            project_name="p1",
            project_uuid=None,
            run_name="j1",
            run_uuid=None,
            run_path="test",
            params=None,
        )
        resolver.resolve_agent_environment()
        assert resolver.namespace == "foo"
        assert {k: v.to_dict() for k, v in resolver.connection_by_names.items()} == {
            connection1.name: connection1.to_dict(),
            connection3.name: connection3.to_dict(),
        }
        assert [s.to_dict() for s in resolver.secrets] == [
            secret1.to_dict(),
            secret2.to_dict(),
        ]
        assert resolver.artifacts_store.to_dict() == connection1.to_dict()
        assert resolver.polyaxon_sidecar == get_default_sidecar_container()
        assert resolver.polyaxon_init == get_default_init_container()

        # Add run spec to resolve connections
        compiled_operation = V1CompiledOperation.read(
            {
                "version": 1.1,
                "kind": kinds.COMPILED_OPERATION,
                "plugins": {
                    "auth": False,
                    "shm": False,
                    "collectLogs": False,
                    "collectArtifacts": False,
                    "collectResources": False,
                },
                "run": {
                    "kind": V1RunKind.JOB,
                    "container": {"image": "test"},
                    "connections": {
                        connection1.name,
                        connection2.name,
                        connection3.name,
                    },
                },
            }
        )
        resolver = BaseResolver(
            run=None,
            compiled_operation=compiled_operation,
            owner_name="user",
            project_name="p1",
            project_uuid=None,
            run_name="j1",
            run_uuid=None,
            run_path="test",
            params=None,
        )
        resolver.resolve_agent_environment()
        assert resolver.namespace == "foo"
        assert {k: v.to_dict() for k, v in resolver.connection_by_names.items()} == {
            connection3.name: connection3.to_dict(),
            connection2.name: connection2.to_dict(),
            connection1.name: connection1.to_dict(),
        }
        assert [s.to_dict() for s in resolver.secrets] == [
            secret1.to_dict(),
            secret2.to_dict(),
        ]
        assert resolver.artifacts_store.to_dict() == connection1.to_dict()
        assert resolver.polyaxon_sidecar == get_default_sidecar_container()
        assert resolver.polyaxon_init == get_default_init_container()
        AgentConfigManager.CONFIG_PATH = None

    def test_resolve_ray_and_dask_replica_connections(self):
        secret = V1ConnectionResource(name="secret", is_requested=True)
        store, *connections = [
            V1Connection(
                name=name,
                kind=V1ConnectionKind.S3,
                schema_=V1BucketConnection(bucket="s3//:{}".format(name)),
                secret=secret,
            )
            for name in (
                "store",
                "head",
                "worker",
                "large",
                "init",
                "scheduler",
                "unused",
            )
        ]
        settings.AGENT_CONFIG = AgentConfig(
            namespace="foo", artifacts_store=store, connections=connections
        )

        def replica(**kwargs):
            return {"container": {"image": "test"}, **kwargs}

        def resolve(run):
            compiled_operation = V1CompiledOperation.read(
                {
                    "version": 1.1,
                    "kind": kinds.COMPILED_OPERATION,
                    "plugins": {
                        "auth": False,
                        "shm": False,
                        "collectLogs": False,
                        "collectArtifacts": False,
                        "collectResources": False,
                    },
                    "run": run,
                }
            )
            resolver = BaseResolver(
                run=None,
                compiled_operation=compiled_operation,
                owner_name="user",
                project_name="p1",
                project_uuid=None,
                run_name="j1",
                run_uuid=None,
                run_path="test",
                params=None,
            )
            resolver.resolve_agent_environment()
            return compiled_operation, resolver

        init = [{"connection": "init", "git": {"revision": "dev"}}]
        runs = (
            (
                {
                    "kind": V1RunKind.RAYCLUSTER,
                    "head": replica(connections=["head"]),
                    "workers": {
                        "small": replica(connections=["worker"], init=init),
                        "large": replica(connections=["large"]),
                    },
                },
                {"head", "worker", "large"},
            ),
            (
                {
                    "kind": V1RunKind.DASKCLUSTER,
                    "worker": replica(connections=["worker"], init=init),
                    "scheduler": replica(connections=["scheduler"]),
                },
                {"worker", "scheduler"},
            ),
        )
        for run, names in runs:
            with self.subTest(kind=run["kind"]):
                compiled_operation, resolver = resolve(run)
                assert set(resolver.connection_by_names) == {"store", "init", *names}
                assert (
                    CompiledOperationSpecification.get_connections(compiled_operation)
                    == names
                )
                assert CompiledOperationSpecification.get_init_connections(
                    compiled_operation
                ) == {"init"}

        with self.assertRaises(PolyaxonCompilerError):
            resolve(
                {
                    "kind": V1RunKind.RAYCLUSTER,
                    "workers": {"small": replica(connections=["missing"])},
                }
            )

    def test_resolve_service_url_from_params(self):
        settings.AGENT_CONFIG = AgentConfig(
            namespace="foo",
            artifacts_store=V1Connection(
                name="store",
                kind=V1ConnectionKind.S3,
                schema_=V1BucketConnection(bucket="s3//:store"),
            ),
        )

        def resolve(ports, params, matrix=None):
            operation = OperationSpecification.read(
                {
                    "version": 1.1,
                    "kind": kinds.OPERATION,
                    "params": params,
                    "matrix": matrix,
                    "component": {
                        "inputs": [
                            {"name": "port", "type": "int", "value": 6006},
                            {"name": "rewrite", "type": "bool", "value": False},
                            {"name": "external", "type": "bool", "value": False},
                        ],
                        "run": {
                            "kind": V1RunKind.SERVICE,
                            "ports": ports,
                            "rewritePath": "{{ rewrite }}",
                            "isExternal": "{{ external }}",
                            "container": {
                                "image": "test",
                                "args": [
                                    "{{ port }}",
                                    "{{ globals.ports[0] }}",
                                    "{{ globals.base_url }}",
                                ],
                            },
                        },
                    },
                }
            )
            resolver = BaseResolver(
                run=None,
                compiled_operation=OperationSpecification.compile_operation(operation),
                owner_name="user",
                project_name="p1",
                project_uuid=None,
                run_name="j1",
                run_uuid="uuid",
                run_path="test",
                params=operation.params,
            )
            return resolver.resolve().run

        for ports in (["{{ port }}"], "{{ [port] }}"):
            for params, port in (({}, 6006), ({"port": {"value": 7007}}, 7007)):
                with self.subTest(ports=ports, params=params):
                    run = resolve(ports, params)
                    assert run.ports == [port]
                    assert run.container.args == [
                        str(port),
                        str(port),
                        "/services/v1/foo/user/p1/runs/uuid/{}".format(port),
                    ]

        for rewrite, external, service in (
            (True, False, "rewrite-services"),
            (False, True, "external"),
            (True, True, "rewrite-external"),
        ):
            with self.subTest(rewrite=rewrite, external=external):
                params = {
                    "rewrite": {"value": rewrite},
                    "external": {"value": external},
                }
                url = resolve(["{{ port }}"], params).container.args[-1]
                assert url == "/{}/v1/foo/user/p1/runs/uuid/6006".format(service)

        # Only the trials of a matrix know their port
        matrix = {"kind": "mapping", "values": [{"port": 7007}]}
        assert resolve(["{{ port }}"], {}, matrix).ports == ["{{ port }}"]
