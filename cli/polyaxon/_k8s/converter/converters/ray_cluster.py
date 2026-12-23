from typing import Dict, Iterable, Optional

from clipped.utils.json import orjson_dumps
from polyaxon import pkg
from polyaxon._connections import V1Connection, V1ConnectionResource
from polyaxon._flow.operations.compiled_operation import V1CompiledOperation
from polyaxon._flow.plugins import V1Plugins
from polyaxon._flow.run.ray.ray import V1RayCluster
from polyaxon._flow.run.ray.replica import V1RayReplica
from polyaxon._k8s.converter.base import BaseConverter
from polyaxon._k8s.converter.mixins import RayClusterMixin
from polyaxon._k8s.custom_resources.ray_cluster import get_ray_cluster_custom_resource
from polyaxon._k8s.replica import ReplicaSpec


class RayClusterConverter(RayClusterMixin, BaseConverter):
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
        cluster: V1RayCluster = compiled_operation.run

        def _get_replica(replica: Optional[V1RayReplica]) -> Optional[ReplicaSpec]:
            if not replica:
                return None
            custom = {}
            if replica.min_replicas:
                custom["min_replicas"] = replica.min_replicas
            if replica.max_replicas:
                custom["max_replicas"] = replica.max_replicas
            if replica.ray_start_params:
                custom["ray_start_params"] = replica.ray_start_params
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
                custom=custom,
            )

        kv_env_vars = compiled_operation.get_env_io()
        plugins = V1Plugins.get_or_create(
            config=compiled_operation.plugins, auth=default_auth
        )
        head = _get_replica(cluster.head)
        workers = None
        if cluster.workers:
            workers = {n: _get_replica(w) for n, w in cluster.workers.items()}
        labels = self.get_labels(version=pkg.VERSION, labels={})

        return get_ray_cluster_custom_resource(
            namespace=self.namespace,
            resource_name=self.resource_name,
            head=head,
            workers=workers,
            entrypoint=cluster.entrypoint,
            metadata=cluster.metadata,
            runtime_env=orjson_dumps(cluster.runtime_env),
            ray_version=cluster.ray_version,
            termination=compiled_operation.termination,
            collect_logs=plugins.collect_logs,
            sync_statuses=plugins.sync_statuses,
            notifications=plugins.notifications,
            labels=labels,
            annotations=self.annotations,
            enable_in_tree_autoscaling=cluster.enable_in_tree_autoscaling,
            autoscaler_options=cluster.autoscaler_options,
        )
