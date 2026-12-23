from typing import Dict, Iterable, Optional

from polyaxon import pkg
from polyaxon._connections import V1Connection, V1ConnectionResource
from polyaxon._flow.operations.compiled_operation import V1CompiledOperation
from polyaxon._flow.plugins import V1Plugins
from polyaxon._flow.run.dask.dask import V1DaskCluster
from polyaxon._flow.run.dask.replica import V1DaskReplica
from polyaxon._k8s.converter.base import BaseConverter
from polyaxon._k8s.converter.mixins import DaskClusterMixin
from polyaxon._k8s.custom_resources.dask_cluster import get_dask_cluster_custom_resource
from polyaxon._k8s.replica import ReplicaSpec


class DaskClusterConverter(DaskClusterMixin, BaseConverter):
    def get_resource(
        self,
        compiled_operation: V1CompiledOperation,
        artifacts_store: V1Connection,
        connection_by_names: Dict[str, V1Connection],
        secrets: Optional[Iterable[V1ConnectionResource]],
        config_maps: Optional[Iterable[V1ConnectionResource]],
        default_sa: Optional[str] = None,
        default_auth: bool = False,
    ) -> Dict:
        cluster: V1DaskCluster = compiled_operation.run

        def _get_replica(replica: Optional[V1DaskReplica]) -> Optional[ReplicaSpec]:
            if not replica:
                return None
            return self.get_replica_resource(
                plugins=plugins,
                environment=replica.get_kubernetes(),
                volumes=replica.volumes or [],
                init=replica.init or [],
                sidecars=replica.sidecars or [],
                container=replica.container,
                artifacts_store=artifacts_store,
                connections=replica.connections or [],
                connection_by_names=connection_by_names,
                secrets=secrets,
                config_maps=config_maps,
                kv_env_vars=kv_env_vars,
                default_sa=default_sa,
                num_replicas=replica.replicas,
            )

        kv_env_vars = compiled_operation.get_env_io()
        plugins = V1Plugins.get_or_create(
            config=compiled_operation.plugins, auth=default_auth
        )
        worker = _get_replica(cluster.worker)
        scheduler = _get_replica(cluster.scheduler)
        labels = self.get_labels(version=pkg.VERSION, labels={})

        return get_dask_cluster_custom_resource(
            namespace=self.namespace,
            owner_name=self.owner_name,
            project_name=self.project_name,
            run_uuid=self.run_uuid,
            resource_name=self.resource_name,
            worker=worker,
            scheduler=scheduler,
            termination=compiled_operation.termination,
            collect_logs=plugins.collect_logs,
            sync_statuses=plugins.sync_statuses,
            notifications=plugins.notifications,
            labels=labels,
            annotations=self.annotations,
            min_replicas=cluster.min_replicas,
            max_replicas=cluster.max_replicas,
        )
