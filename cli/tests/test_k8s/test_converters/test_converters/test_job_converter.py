import uuid

from polyaxon import settings
from polyaxon._auxiliaries import V1PolyaxonInitContainer, V1PolyaxonSidecarContainer
from polyaxon._connections import (
    V1BucketConnection,
    V1ClaimConnection,
    V1Connection,
    V1ConnectionKind,
    V1ConnectionResource,
)
from polyaxon._env_vars.keys import ENV_KEYS_RUN_INSTANCE
from polyaxon._flow.init import V1Init
from polyaxon._flow.plugins import V1Plugins
from polyaxon._k8s import k8s_schemas
from polyaxon._k8s.converter.converters import CONVERTERS
from polyaxon._polyaxonfile.specs import (
    CompiledOperationSpecification,
    OperationSpecification,
)
from polyaxon._schemas.types import (
    V1ArtifactsType,
    V1DockerfileType,
    V1FileType,
    V1GitType,
    V1TensorboardType,
)
from polyaxon._services.values import PolyaxonServices
from polyaxon._vendor.k8s.serialization import sanitize_for_serialization
from tests.test_k8s.test_converters.base import BaseConverterTest
from traceml.artifacts import V1ArtifactKind


class TestJobConverter(BaseConverterTest):
    def setUp(self):
        super().setUp()
        settings.AGENT_CONFIG.app_secret_name = "polyaxon"
        settings.AGENT_CONFIG.agent_secret_name = "agent"
        settings.CLIENT_CONFIG.host = "https://polyaxon.com"

    def assert_containers(self, results, expected):
        for c in results:
            if "default" not in c.name and "auth" not in c.name:
                c.name = "-".join(c.name.split("-")[:-1])
        for c in expected:
            if "default" not in c.name and "auth" not in c.name:
                c.name = "-".join(c.name.split("-")[:-1])
        assert results == expected

    def test_get_main_env_vars(self):
        self.converter.base_env_vars = True
        env_vars = self.converter._get_main_env_vars(
            plugins=None,
            kv_env_vars=[],
            artifacts_store_name=None,
            connections=None,
            secrets=None,
            config_maps=None,
        )
        assert env_vars == self.converter._get_base_env_vars(
            namespace=self.converter.namespace,
            resource_name=self.converter.resource_name,
            use_proxy_env_vars_use_in_ops=False,
            log_level=None,
        )
        self.converter.base_env_vars = False
        env_vars = self.converter._get_main_env_vars(
            plugins=None,
            kv_env_vars=[],
            artifacts_store_name=None,
            connections=None,
            secrets=None,
            config_maps=None,
        )
        assert env_vars == self.converter._get_service_env_vars(
            service_header=PolyaxonServices.RUNNER
        )

    def test_get_init_containers_with_auth(self):
        containers = self.converter.get_init_containers(
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
            plugins=V1Plugins.get_or_create(
                V1Plugins(collect_logs=False, collect_artifacts=False, auth=True)
            ),
            artifacts_store=None,
            init_connections=None,
            connection_by_names={},
            init_containers=[],
        )
        assert containers == [
            self.converter._get_auth_context_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                run_path=self.converter.run_path,
                env=self.converter._get_auth_service_env_vars(),
            )
        ]

    def test_get_init_containers_none(self):
        containers = self.converter.get_init_containers(
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
            plugins=None,
            artifacts_store=None,
            init_connections=None,
            connection_by_names={},
            init_containers=[],
        )
        assert containers == []

    def test_get_tracked_init_containers_dedupes_env_vars(self):
        store = V1Connection(
            name="test_s3",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
        )
        init_connections = [
            V1Init(dockerfile=V1DockerfileType(image="foo/test")),
            V1Init(file=V1FileType(filename="script.py", content="print('test')")),
            V1Init(
                tensorboard=V1TensorboardType(
                    port=8000,
                    uuids=uuid.uuid4().hex,
                )
            ),
        ]

        for base_env_vars in (False, True):
            self.converter.base_env_vars = base_env_vars
            containers = self.converter.get_init_containers(
                plugins=None,
                artifacts_store=store,
                init_connections=init_connections,
                init_containers=[],
                connection_by_names={},
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
            )

            assert len(containers) == 3
            for container in containers:
                env_names = [env.name for env in container.env or []]
                assert len(env_names) == len(set(env_names))
                assert env_names.count(ENV_KEYS_RUN_INSTANCE) == 1

    def test_get_init_containers_with_claim_outputs(self):  # TODO
        store = V1Connection(
            name="test_claim",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(
                mount_path="/claim/path", volume_claim="claim", read_only=True
            ),
        )

        # No context to enable the outputs
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=store.name,
            init_connections=None,
            connection_by_names={},
            init_containers=[],
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        assert containers == []

        # Enable outputs
        containers = self.converter.get_init_containers(
            plugins=V1Plugins.get_or_create(
                V1Plugins(collect_artifacts=True, collect_logs=False)
            ),
            artifacts_store=store,
            connection_by_names={},
            init_connections=None,
            init_containers=[],
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        self.assert_containers(
            containers,
            [
                self.converter._get_artifacts_path_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    artifacts_store=store,
                    run_path=self.converter.run_path,
                    auto_resume=True,
                ),
            ],
        )

        # Use store for init
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=None,
            connection_by_names={store.name: store},
            init_connections=[V1Init(connection=store.name)],
            init_containers=[],
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        self.assert_containers(
            containers,
            [
                self.converter._get_store_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    connection=store,
                    artifacts=None,
                    paths=None,
                    env=self.converter._get_init_service_env_vars(),
                    run_path=self.converter.run_path,
                )
            ],
        )

        # Use store for init and outputs
        containers = self.converter.get_init_containers(
            plugins=V1Plugins.get_or_create(
                V1Plugins(collect_artifacts=True, collect_logs=False)
            ),
            artifacts_store=store,
            init_connections=[V1Init(connection=store.name)],
            connection_by_names={store.name: store},
            init_containers=[],
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        self.assert_containers(
            containers,
            [
                self.converter._get_artifacts_path_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    artifacts_store=store,
                    run_path=self.converter.run_path,
                    auto_resume=True,
                ),
                self.converter._get_store_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    connection=store,
                    artifacts=None,
                    paths=None,
                    env=self.converter._get_init_service_env_vars(),
                    run_path=self.converter.run_path,
                    is_default_artifacts_store=True,
                ),
            ],
        )

        # Add Store
        store1 = V1Connection(
            name="test_s3",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
            secret=None,
        )

        containers = self.converter.get_init_containers(
            plugins=V1Plugins.get_or_create(
                V1Plugins(collect_artifacts=True, collect_logs=False, auth=True)
            ),
            artifacts_store=store,
            init_connections=[
                V1Init(
                    connection=store.name,
                    artifacts=V1ArtifactsType(
                        files=["/foo", "/bar", ["from-foo", "to-foo"]]
                    ),
                ),
                V1Init(
                    connection=store1.name,
                    artifacts=V1ArtifactsType(
                        files=["/foo", "/bar", ["from-foo", "to-foo"]]
                    ),
                ),
                V1Init(
                    connection=store1.name,
                    paths=["/foo", "/bar", ["from-foo", "to-foo"]],
                ),
            ],
            connection_by_names={store.name: store, store1.name: store1},
            init_containers=[],
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        self.assert_containers(
            containers,
            [
                self.converter._get_auth_context_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    run_path=self.converter.run_path,
                    env=self.converter._get_auth_service_env_vars(),
                ),
                self.converter._get_artifacts_path_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    artifacts_store=store,
                    run_path=self.converter.run_path,
                    auto_resume=True,
                ),
                self.converter._get_store_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    connection=store,
                    artifacts=V1ArtifactsType(
                        files=["/foo", "/bar", ["from-foo", "to-foo"]]
                    ),
                    paths=None,
                    env=self.converter._get_init_service_env_vars(),
                    run_path=self.converter.run_path,
                    is_default_artifacts_store=True,
                ),
                self.converter._get_store_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    connection=store1,
                    artifacts=V1ArtifactsType(
                        files=["/foo", "/bar", ["from-foo", "to-foo"]]
                    ),
                    paths=None,
                    env=self.converter._get_init_service_env_vars(),
                    run_path=self.converter.run_path,
                ),
                self.converter._get_store_init_container(
                    polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                    connection=store1,
                    artifacts=None,
                    paths=["/foo", "/bar", ["from-foo", "to-foo"]],
                    env=self.converter._get_init_service_env_vars(),
                    run_path=self.converter.run_path,
                ),
            ],
        )

    def test_get_init_containers_with_dockerfiles(self):
        dockerfile_args1 = V1DockerfileType(
            image="foo/test", lang_env="LANG", env=[], run=["step1", "step2"]
        )
        dockerfile_args2 = V1DockerfileType(
            image="foo/test",
            lang_env="LANG",
            env=[],
            run=["step1", "step2"],
            filename="dockerfile2",
            path=["/test"],
        )
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=None,
            init_connections=[
                V1Init(dockerfile=dockerfile_args1),
                V1Init(dockerfile=dockerfile_args2, path="/test"),
            ],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        expected_containers = [
            self.converter._get_dockerfile_init_container(
                dockerfile_args=dockerfile_args1,
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                env=self.converter._get_init_service_env_vars(),
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
            self.converter._get_dockerfile_init_container(
                dockerfile_args=dockerfile_args2,
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                env=self.converter._get_init_service_env_vars(),
                mount_path="/test",
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
        ]

        self.assert_containers(expected_containers, containers)

    def test_get_init_containers_with_files(self):
        file_args1 = V1FileType(filename="test.sh", content="test", chmod="+x")
        file_args2 = V1FileType(
            filename="test.csv",
            content="csv",
            kind=V1ArtifactKind.CSV,
        )
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=None,
            init_connections=[
                V1Init(file=file_args1),
                V1Init(file=file_args2, path="/test"),
            ],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        expected_containers = [
            self.converter._get_file_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                file_args=file_args1,
                env=self.converter._get_init_service_env_vars(),
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
            self.converter._get_file_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                file_args=file_args2,
                env=self.converter._get_init_service_env_vars(),
                mount_path="/test",
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
        ]

        self.assert_containers(expected_containers, containers)

    def test_get_init_containers_with_tensorboard(self):
        store = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
        )
        uuids = [uuid.uuid4(), uuid.uuid4()]
        tb_args1 = V1TensorboardType(port=8000, uuids=uuids, plugins="plug1,plug2")
        tb_args2 = V1TensorboardType(port=8000, uuids=uuids[0].hex, use_names=True)
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=store,
            init_connections=[
                V1Init(tensorboard=tb_args1),
                V1Init(tensorboard=tb_args2, path="/test"),
            ],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        expected_containers = [
            self.converter._get_tensorboard_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                artifacts_store=store,
                tb_args=tb_args1,
                env=self.converter._get_init_service_env_vars(),
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
            self.converter._get_tensorboard_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                artifacts_store=store,
                tb_args=tb_args2,
                env=self.converter._get_init_service_env_vars(),
                mount_path="/test",
                plugins=None,
                run_path=self.converter.run_path,
                run_instance=self.converter.run_instance,
            ),
        ]

        self.assert_containers(expected_containers, containers)

    def test_get_init_containers_with_git_without_connection(self):
        git1 = V1GitType(revision="test", url="https://test.com")
        git2 = V1GitType(
            revision="test",
            url="https://test.com",
            flags=["--falg1", "--flag2=test", "k=v"],
        )
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=None,
            init_connections=[
                V1Init(git=git1, container=k8s_schemas.V1Container(name="test")),
                V1Init(git=git2, path="/test"),
            ],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        expected_containers = [
            self.converter._get_git_init_container(
                connection=V1Connection(
                    name=git1.get_name(),
                    kind=V1ConnectionKind.GIT,
                    schema_=git1.to_connection(),
                ),
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                env=self.converter._get_init_service_env_vars(),
                plugins=None,
                run_path=self.converter.run_path,
            ),
            self.converter._get_git_init_container(
                container=k8s_schemas.V1Container(name="test"),
                connection=V1Connection(
                    name=git2.get_name(),
                    kind=V1ConnectionKind.GIT,
                    schema_=git2.to_connection(),
                ),
                mount_path="/test",
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                env=self.converter._get_init_service_env_vars(),
                plugins=None,
                run_path=self.converter.run_path,
            ),
        ]
        self.assert_containers(expected_containers, containers)

    def test_get_init_containers_with_store_outputs(self):
        store = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
        )

        # No context
        containers = self.converter.get_init_containers(
            plugins=None,
            artifacts_store=store,
            init_connections=[],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        assert containers == []

        # With context
        containers = self.converter.get_init_containers(
            plugins=V1Plugins.get_or_create(
                V1Plugins(collect_artifacts=True, collect_logs=False, auth=True)
            ),
            artifacts_store=store,
            init_connections=[],
            init_containers=[],
            connection_by_names={},
            polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
        )
        assert containers == [
            self.converter._get_auth_context_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                run_path=self.converter.run_path,
                env=self.converter._get_auth_service_env_vars(),
            ),
            self.converter._get_artifacts_path_init_container(
                polyaxon_init=V1PolyaxonInitContainer(image="foo/foo"),
                artifacts_store=store,
                run_path=self.converter.run_path,
                auto_resume=True,
            ),
        ]

    def test_get_sidecars(self):
        assert (
            self.converter.get_sidecar_containers(
                plugins=None,
                artifacts_store=None,
                sidecar_containers=[],
                polyaxon_sidecar=V1PolyaxonSidecarContainer(
                    image="sidecar/sidecar", sleep_interval=12, sync_interval=-1
                ),
            )
            == []
        )

        # Store with single path, no secret is passed and not required
        store = V1Connection(
            name="test",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
        )
        plugins = V1Plugins.get_or_create(
            V1Plugins(collect_logs=True, collect_artifacts=True, auth=True)
        )
        assert self.converter.get_sidecar_containers(
            plugins=plugins,
            artifacts_store=store,
            sidecar_containers=[],
            polyaxon_sidecar=V1PolyaxonSidecarContainer(
                image="sidecar/sidecar", sleep_interval=12, sync_interval=12
            ),
        ) == [
            self.converter._get_sidecar_container(
                container_id="dummy",
                plugins=plugins,
                env=self.converter._get_polyaxon_sidecar_service_env_vars(),
                polyaxon_sidecar=V1PolyaxonSidecarContainer(
                    image="sidecar/sidecar", sleep_interval=12, sync_interval=12
                ),
                artifacts_store=store,
                run_path=self.converter.run_path,
            )
        ]

        secret1 = V1ConnectionResource(
            name="test1",
            items=["item1", "item2"],
            is_requested=True,
        )
        store.secret = secret1

        polyaxon_sidecar = V1PolyaxonSidecarContainer(
            image="sidecar/sidecar",
            image_pull_policy=None,
            sleep_interval=12,
            sync_interval=-1,
        )

        assert self.converter.get_sidecar_containers(
            plugins=plugins,
            artifacts_store=store,
            polyaxon_sidecar=polyaxon_sidecar,
            sidecar_containers=[],
        ) == [
            self.converter._get_sidecar_container(
                container_id="dummy",
                plugins=plugins,
                env=self.converter._get_polyaxon_sidecar_service_env_vars(),
                polyaxon_sidecar=polyaxon_sidecar,
                artifacts_store=store,
                run_path=self.converter.run_path,
            )
        ]

    def test_main_container_preserves_compiled_command_args(self):
        operation = OperationSpecification.read(
            {
                "kind": "operation",
                "params": {
                    "seed": {"value": 0},
                    "dropout": {"value": 0.0},
                    "verbose": {"value": False},
                    "ckpt": {"value": None},
                    "empty": {"value": ""},
                },
                "component": {
                    "inputs": [
                        {"name": "seed", "type": "int"},
                        {"name": "dropout", "type": "float"},
                        {"name": "verbose", "type": "bool"},
                    ],
                    "run": {
                        "kind": "job",
                        "container": {
                            "image": "test",
                            "command": ["python", "script.py"],
                            "args": [
                                "--static",
                                "0",
                                "--seed",
                                "{{ seed }}",
                                "--dropout",
                                "{{ dropout }}",
                                "--verbose",
                                "{{ verbose }}",
                                "{{ ckpt }}",
                                "{{ empty }}",
                                "--cfg",
                                '{"lr": 0.1}',
                                "--n",
                                "1e3",
                                "+1",
                                "0x10",
                                '"v1"',
                                "[]",
                                "--end",
                            ],
                        },
                    },
                },
            }
        )
        run_config = OperationSpecification.compile_operation(operation)
        run_config.apply_params(params=operation.params)
        run_config = CompiledOperationSpecification.apply_operation_contexts(run_config)
        run_config = CompiledOperationSpecification.apply_runtime_contexts(run_config)

        container = self.converter.get_main_container(
            main_container=run_config.run.container,
            plugins=None,
            artifacts_store=None,
            init_connections=[],
            connections=[],
            connection_by_names={},
            secrets=[],
            config_maps=[],
            kv_env_vars=[],
            ports=None,
        )

        assert container.command == ["python", "script.py"]
        assert container.args == [
            "--static",
            "0",
            "--seed",
            "0",
            "--dropout",
            "0.0",
            "--verbose",
            "False",
            "--cfg",
            '{"lr": 0.1}',
            "--n",
            "1e3",
            "+1",
            "0x10",
            '"v1"',
            "[]",
            "--end",
        ]

    def test_main_container_keeps_zero_from_whole_field_list_template(self):
        for inputs in ([], [{"name": "extra", "type": "list"}]):
            with self.subTest(inputs=inputs):
                operation = OperationSpecification.read(
                    {
                        "kind": "operation",
                        "params": {"extra": {"value": ["--a", "1", "--b", "0"]}},
                        "component": {
                            "inputs": inputs,
                            "run": {
                                "kind": "job",
                                "container": {
                                    "image": "test",
                                    "command": ["echo"],
                                    "args": "{{ extra }}",
                                },
                            },
                        },
                    }
                )
                run_config = OperationSpecification.compile_operation(operation)
                run_config.apply_params(params=operation.params)
                run_config = CompiledOperationSpecification.apply_operation_contexts(
                    run_config
                )
                run_config = CompiledOperationSpecification.apply_runtime_contexts(
                    run_config
                )

                assert run_config.run.container.args == ["--a", 1, "--b", 0]

                container = self.converter.get_main_container(
                    main_container=run_config.run.container,
                    plugins=None,
                    artifacts_store=None,
                    init_connections=[],
                    connections=[],
                    connection_by_names={},
                    secrets=[],
                    config_maps=[],
                    kv_env_vars=[],
                    ports=None,
                )

                assert container.command == ["echo"]
                assert container.args == ["--a", "1", "--b", "0"]

    def test_main_container(self):
        store = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.S3,
            schema_=V1BucketConnection(bucket="s3://foo"),
            secret=None,
        )
        plugins = V1Plugins.get_or_create(
            V1Plugins(collect_artifacts=False, docker=False, shm=False), auth=True
        )
        main_container = k8s_schemas.V1Container(
            name="main",
            image="foo/test",
            image_pull_policy="IfNotPresent",
            command=["foo", "bar"],
            args=["arg1", "arg2"],
        )
        container = self.converter.get_main_container(
            main_container=main_container,
            plugins=plugins,
            artifacts_store=store,
            init_connections=[],
            connections=[],
            connection_by_names={},
            secrets=[],
            config_maps=[],
            kv_env_vars=[],
            ports=None,
        )
        expected_container = self.converter._get_main_container(
            container_id="dummy",
            main_container=main_container,
            plugins=plugins,
            artifacts_store=store,
            connections=[],
            init=[],
            connection_by_names={},
            secrets=[],
            config_maps=[],
            kv_env_vars=[],
            ports=None,
            run_path="/test",
        )

        assert container == expected_container

    def test_resources_shm_sets_the_volume_of_each_role(self):
        def get_role(**shm):
            return {
                "container": {"image": "foo"},
                "resources": {"memory": "..8Gi", **shm},
            }

        def get_spec(run, **plugins):
            plugins = {"collectArtifacts": False, "collectLogs": False, **plugins}
            compiled = OperationSpecification.compile_operation(
                OperationSpecification.read({"run": run, "plugins": plugins})
            )
            compiled = CompiledOperationSpecification.apply_operation_contexts(compiled)
            compiled = CompiledOperationSpecification.apply_runtime_contexts(compiled)
            # Agents read the compiled content
            compiled = CompiledOperationSpecification.read(compiled.to_json())
            resource = CONVERTERS[compiled.run.kind](
                owner_name="owner-name",
                project_name="project-name",
                run_name="run-name",
                run_uuid="run_uuid",
                polyaxon_init=V1PolyaxonInitContainer(image="foo/init", image_tag=""),
            ).get_resource(
                compiled_operation=compiled,
                artifacts_store=None,
                connection_by_names={},
                secrets=[],
                config_maps=[],
            )
            return sanitize_for_serialization(resource)

        def get_job(plugins=None, **shm):
            run = {"kind": "job", **get_role(**shm)}
            return get_spec(run, **(plugins or {}))["batchJobSpec"]

        pytorch = get_spec(
            {
                "kind": "pytorchjob",
                "master": {"replicas": 1, **get_role()},
                "worker": {"replicas": 2, **get_role(shm="4Gi")},
            }
        )["pytorchJobSpec"]["replicaSpecs"]
        ray = get_spec(
            {
                "kind": "raycluster",
                "head": get_role(shm=0),
                "workers": {
                    "small": {"replicas": 1, **get_role(shm="2Gi")},
                    "large": {"replicas": 1, **get_role(shm="8Gi")},
                },
            }
        )["rayClusterSpec"]
        uncapped = {"medium": "Memory"}
        for name, role, empty_dir in (
            ("job", get_job(), uncapped),
            ("job 0", get_job(shm=0), None),
            ("job size", get_job(shm="2Gi"), {**uncapped, "sizeLimit": "2Gi"}),
            ("plugin false", get_job({"shm": False}), None),
            (
                "plugin false, size",
                get_job({"shm": False}, shm="2Gi"),
                {**uncapped, "sizeLimit": "2Gi"},
            ),
            ("plugin true, 0", get_job({"shm": True}, shm=0), None),
            ("master", pytorch["Master"], uncapped),
            ("worker", pytorch["Worker"], {**uncapped, "sizeLimit": "4Gi"}),
            ("head", ray["head"], None),
            ("small", ray["workers"][0], {**uncapped, "sizeLimit": "2Gi"}),
            ("large", ray["workers"][1], {**uncapped, "sizeLimit": "8Gi"}),
        ):
            with self.subTest(role=name):
                spec = role["template"]["spec"]
                volumes = [
                    v["emptyDir"]
                    for v in spec.get("volumes") or []
                    if v["name"] == "shm"
                ]
                assert volumes == ([empty_dir] if empty_dir else [])
                container = spec["containers"][0]
                assert container["resources"] == {"limits": {"memory": "8Gi"}}
                mounts = [m["mountPath"] for m in container.get("volumeMounts") or []]
                assert mounts.count("/dev/shm") == len(volumes)
