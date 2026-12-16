from pathlib import Path
import pytest
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fsspec.implementations.local import LocalFileSystem

from polyaxon._auxiliaries import V1PolyaxonInitContainer, get_init_resources
from polyaxon._connections import (
    V1BucketConnection,
    V1ClaimConnection,
    V1Connection,
    V1ConnectionKind,
    V1ConnectionResource,
)
from polyaxon._containers.names import (
    INIT_ARTIFACTS_CONTAINER_PREFIX,
    generate_container_name,
)
from polyaxon._containers.pull_policy import PullPolicy
from polyaxon._contexts import paths as ctx_paths
from polyaxon._init.artifacts import download_artifact
from polyaxon._k8s import k8s_schemas
from polyaxon._runner.converter.common import constants
from polyaxon._runner.converter.common.volumes import get_volume_name
from polyaxon._runner.converter.init.store import get_volume_args
from polyaxon.exceptions import PolyaxonConverterError
from polyaxon.schemas import V1Init, V1Plugins
from tests.test_k8s.test_converters.base import BaseConverterTest


@pytest.mark.converter_mark
class TestInitStore(BaseConverterTest):
    def test_get_base_store_container_with_none_values(self):
        with self.assertRaises(PolyaxonConverterError):
            self.converter._get_base_store_container(
                container=k8s_schemas.V1Container(name="init"),
                container_name=None,
                polyaxon_init=V1PolyaxonInitContainer(),
                store=None,
                env=None,
                env_from=None,
                volume_mounts=None,
                args=None,
            )

    def test_get_base_store_container_with_store_without_secret(self):
        bucket_store_without_secret = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.GCS,
            schema_=V1BucketConnection(bucket="gs//:foo"),
        )
        container = self.converter._get_base_store_container(
            container=k8s_schemas.V1Container(name="test"),
            container_name="init",
            polyaxon_init=V1PolyaxonInitContainer(image_tag=""),
            store=bucket_store_without_secret,
            env=None,
            env_from=None,
            volume_mounts=None,
            args=None,
        )

        assert container.name == "init"
        assert container.image == "polyaxon/polyaxon-init"
        assert container.image_pull_policy is None
        assert container.command == ["/bin/sh", "-c"]
        assert container.args is None
        assert (
            self.converter._get_connection_env_var(
                connection=bucket_store_without_secret
            )
            == []
        )
        assert container.env == [
            self.converter._get_connections_catalog_env_var(
                connections=[bucket_store_without_secret]
            )
        ]
        assert container.env_from == []
        assert container.resources is not None
        assert container.volume_mounts == []

    def test_get_base_store_container_with_store_with_secret(self):
        non_mount_resource1 = V1ConnectionResource(
            name="ref",
            items=["item1", "item2"],
            is_requested=False,
        )
        bucket_store_with_secret = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.GCS,
            schema_=V1BucketConnection(bucket="gs//:foo"),
            secret=non_mount_resource1,
        )
        container = self.converter._get_base_store_container(
            container=k8s_schemas.V1Container(name="init"),
            container_name="init",
            polyaxon_init=V1PolyaxonInitContainer(image_tag=""),
            store=bucket_store_with_secret,
            env=None,
            env_from=None,
            volume_mounts=None,
            args=None,
        )
        assert container.name == "init"
        assert container.image == "polyaxon/polyaxon-init"
        assert container.image_pull_policy is None
        assert container.command == ["/bin/sh", "-c"]
        assert container.args is None

        assert (
            self.converter._get_connection_env_var(connection=bucket_store_with_secret)
            == []
        )
        assert container.env == self.converter._get_items_from_secret(
            secret=non_mount_resource1
        ) + [
            self.converter._get_connections_catalog_env_var(
                connections=[bucket_store_with_secret]
            )
        ]
        assert container.env_from == []
        assert container.resources is not None
        assert container.volume_mounts == []

        mount_resource1 = V1ConnectionResource(
            name="resource",
            items=["item1", "item2"],
            mount_path="/tmp1",
            is_requested=False,
        )
        bucket_store_with_secret.secret = mount_resource1
        container = self.converter._get_base_store_container(
            container=k8s_schemas.V1Container(name="init"),
            container_name="init",
            polyaxon_init=V1PolyaxonInitContainer(image_tag=""),
            store=bucket_store_with_secret,
            env=None,
            env_from=None,
            volume_mounts=None,
            args=None,
        )
        assert container.name == "init"
        assert container.image == "polyaxon/polyaxon-init"
        assert container.image_pull_policy is None
        assert container.command == ["/bin/sh", "-c"]
        assert container.args is None
        assert (
            self.converter._get_connection_env_var(connection=bucket_store_with_secret)
            == []
        )
        assert container.env == [
            self.converter._get_connections_catalog_env_var(
                connections=[bucket_store_with_secret]
            )
        ]
        assert container.env_from == []
        assert container.resources is not None
        assert container.volume_mounts == [
            self.converter._get_mount_from_resource(resource=mount_resource1)
        ]

    def test_get_base_store_container_with_mount_store(self):
        claim_store = V1Connection(
            name="test_claim",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(
                mount_path="/tmp", volume_claim="test", read_only=True
            ),
        )

        container = self.converter._get_base_store_container(
            container=k8s_schemas.V1Container(name="init"),
            container_name="init",
            polyaxon_init=V1PolyaxonInitContainer(image_tag=""),
            store=claim_store,
            env=None,
            env_from=None,
            volume_mounts=None,
            args=None,
        )
        assert container.name == "init"
        assert container.image == "polyaxon/polyaxon-init"
        assert container.image_pull_policy is None
        assert container.command == ["/bin/sh", "-c"]
        assert container.args is None
        assert self.converter._get_connection_env_var(connection=claim_store) == []
        assert container.env == [
            self.converter._get_connections_catalog_env_var(connections=[claim_store])
        ]
        assert container.env_from == []
        assert container.resources is not None
        assert container.volume_mounts == [
            self.converter._get_mount_from_store(store=claim_store)
        ]

    def test_get_base_container(self):
        store = V1Connection(
            name="test_claim",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(
                mount_path="/tmp", volume_claim="test", read_only=True
            ),
        )
        env = [self.converter._get_env_var(name="key", value="value")]
        env_from = [k8s_schemas.V1EnvFromSource(secret_ref={"name": "ref"})]
        mounts = [k8s_schemas.V1VolumeMount(name="test", mount_path="/test")]
        container = self.converter._get_base_store_container(
            container=k8s_schemas.V1Container(name="init"),
            container_name="init",
            polyaxon_init=V1PolyaxonInitContainer(
                image="foo/foo",
                image_tag="",
                image_pull_policy=PullPolicy.IF_NOT_PRESENT,
            ),
            store=store,
            env=env,
            env_from=env_from,
            volume_mounts=mounts,
            args=["test"],
        )
        assert container.name == "init"
        assert container.image == "foo/foo"
        assert container.image_pull_policy == "IfNotPresent"
        assert container.command == ["/bin/sh", "-c"]
        assert container.args == ["test"]
        assert container.env == env
        assert container.env_from == env_from
        assert container.resources is not None
        assert container.volume_mounts == mounts + [
            self.converter._get_mount_from_store(store=store)
        ]

    def test_init_paths_use_the_default_or_explicit_store(self):
        default = V1Connection(
            name="artifacts",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(mount_path="/local", volume_claim="local"),
        )
        shared = V1Connection(
            name="source",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(mount_path="/shared", volume_claim="shared"),
        )
        paths = [["owner/code", "code/"]]
        local, explicit = self.converter._handle_init_connections(
            polyaxon_init=V1PolyaxonInitContainer(),
            artifacts_store=default,
            init_connections=[
                V1Init(paths=paths),
                V1Init(connection="source", paths=paths),
            ],
            connection_by_names={"source": shared},
            plugins=V1Plugins(),
        )
        assert "--connection-name=artifacts" in local.args[0]
        assert "--path-from=/local/owner/code" in local.args[0]
        assert "--connection-name=source" in explicit.args[0]
        assert "--path-from=/shared/owner/code" in explicit.args[0]

    @pytest.mark.init_mark
    def test_init_path_with_shared_and_isolated_stores(self):
        with (
            TemporaryDirectory() as tmp,
            patch("polyaxon._fs.fs.get_fs_from_name", return_value=LocalFileSystem()),
        ):
            root = Path(tmp)
            source = root / "shared" / "owner" / "code"
            source.mkdir(parents=True)
            (source / "jobs.py").write_text("value = 42")

            for store in ("shared", "isolated"):
                download_artifact(
                    connection_name="artifacts",
                    connection_kind="host_path",
                    path_from=str(root / store / "owner" / "code"),
                    path_to=str(root / "child" / store),
                    is_file=False,
                    raise_errors=False,
                    sync_fw=False,
                    check_path=True,
                )

            assert (root / "child" / "shared" / "jobs.py").read_text() == "value = 42"
            # With the initializer's default error handling a missing folder is silent.
            assert not list((root / "child" / "isolated").iterdir())

    def test_get_store_container_mount_stores(self):
        # Managed store
        store = V1Connection(
            name="test_claim",
            kind=V1ConnectionKind.VOLUME_CLAIM,
            schema_=V1ClaimConnection(
                mount_path="/tmp", volume_claim="test", read_only=True
            ),
        )
        container = self.converter._get_store_init_container(
            polyaxon_init=V1PolyaxonInitContainer(
                image="foo/foo",
                image_tag="foo",
                image_pull_policy=PullPolicy.IF_NOT_PRESENT,
            ),
            connection=store,
            artifacts=None,
            paths=None,
            run_path=self.converter.run_path,
        )
        mount_path = ctx_paths.CONTEXT_MOUNT_ARTIFACTS_FORMAT.format(store.name)
        assert (
            generate_container_name(INIT_ARTIFACTS_CONTAINER_PREFIX, store.name, False)
            in container.name
        )
        assert container.image == "foo/foo:foo"
        assert container.image_pull_policy == "IfNotPresent"
        assert container.command == ["/bin/sh", "-c"]
        assert container.args == [
            get_volume_args(
                store=store, mount_path=mount_path, artifacts=None, paths=None
            )
        ]
        assert self.converter._get_connection_env_var(connection=store) == []
        assert container.env == [
            self.converter._get_connections_catalog_env_var(connections=[store])
        ]
        assert container.env_from == []
        assert container.resources is not None
        assert container.volume_mounts == [
            self.converter._get_connections_context_mount(
                name=constants.VOLUME_MOUNT_ARTIFACTS,
                mount_path=ctx_paths.CONTEXT_MOUNT_ARTIFACTS,
                run_path=self.converter.run_path,
            ),
            self.converter._get_mount_from_store(store=store),
        ]

    def test_get_store_container_bucket_stores(self):
        mount_path = "/test-path"
        resource1 = V1ConnectionResource(
            name="ref",
            items=["item1", "item2"],
            is_requested=False,
        )
        store = V1Connection(
            name="test_gcs",
            kind=V1ConnectionKind.GCS,
            schema_=V1BucketConnection(bucket="gs//:foo"),
            secret=resource1,
        )
        container = self.converter._get_store_init_container(
            polyaxon_init=V1PolyaxonInitContainer(
                image="foo/foo",
                image_tag="",
                image_pull_policy=PullPolicy.IF_NOT_PRESENT,
            ),
            connection=store,
            artifacts=None,
            paths=None,
            run_path=self.converter.run_path,
            mount_path=mount_path,
        )
        assert (
            generate_container_name(INIT_ARTIFACTS_CONTAINER_PREFIX, store.name, False)
            in container.name
        )
        assert container.image == "foo/foo"
        assert container.image_pull_policy == "IfNotPresent"
        assert container.command == ["/bin/sh", "-c"]
        assert container.args == [
            get_volume_args(
                store=store,
                mount_path=mount_path,
                artifacts=None,
                paths=None,
            )
        ]
        assert container.env is not None
        assert container.env_from == []
        assert container.resources == get_init_resources()
        assert container.volume_mounts == [
            self.converter._get_connections_context_mount(
                name=get_volume_name(mount_path),
                mount_path=mount_path,
                run_path=self.converter.run_path,
            )
        ]
