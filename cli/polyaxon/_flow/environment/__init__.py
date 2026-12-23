from typing import Dict, List, Optional, Union
from typing_extensions import Literal

from clipped.compact.pydantic import (
    Field,
    StrictStr,
    field_validator,
    validation_after,
    validation_always,
    validation_before,
)
from clipped.types import GenericStr

from polyaxon._k8s import k8s_schemas, k8s_validation
from polyaxon._schemas.base import BaseSchemaModel


class V1Environment(BaseSchemaModel):
    """The environment section allows to alter the
    configuration of the runtime of your jobs, experiments, and services.

    Based on this section you can define several information
    that will be injected into the pod running on Kubernetes, e.g. the node selector.

    `kubernetes` and `environment` are two names for the same section, use one of them.
    `kubernetes` is available in Polyaxon 2.23.0 and later.
    In Python, `V1Kubernetes` and `V1Environment` are the same class.

    ```yaml
    >>> kubernetes:
    >>>   nodeSelector:
    >>>     node-pool: gpu
    ```

    Args:
        labels: Dict, optional
        annotations: Dict, optional
        node_selector: Dict, optional
        affinity: V1Affinity, optional
        tolerations: List[V1Toleration], optional
        node_name: str, optional
        service_account_name: str, optional
        host_aliases: V1HostAlias, optional
        security_context: V1PodSecurityContext, optional
        image_pull_secrets: List[str], optional
        host_network: bool, optional
        host_pid: bool, optional
        dns_policy: str, optional
        dns_config: V1PodDNSConfig, optional
        scheduler_name: str, optional
        priority_class_name: str, optional
        priority: int, optional
        restart_policy: str, optional

    ## YAML usage

    ```yaml
    >>> environment:  # or kubernetes
    >>>   labels:
    >>>   annotations:
    >>>   nodeSelector:
    >>>   affinity:
    >>>   tolerations:
    >>>   nodeName:
    >>>   serviceAccountName:
    >>>   hostAliases:
    >>>   securityContext:
    >>>   imagePullSecrets:
    >>>   hostNetwork:
    >>>   hostPID:
    >>>   dnsPolicy:
    >>>   dnsConfig:
    >>>   schedulerName:
    >>>   priorityClassName:
    >>>   priority:
    >>>   restartPolicy:
    ```

    ## Python usage

    ```python
    >>> from polyaxon.schemas import V1Environment  # or V1Kubernetes
    >>> from polyaxon import k8s
    >>> environment = V1Environment(
    >>>     labels={
    >>>         "key1" : "value1",
    >>>         "key2" : "value2"
    >>>     },
    >>>     annotations={
    >>>         "key1" : "value1",
    >>>         "key2" : "value2"
    >>>     },
    >>>     node_selector={
    >>>         "node_label": "node_value"
    >>>     },
    >>>     affinity=k8s_schemas.V1Affinity(...),
    >>>     tolerations=k8s_schemas.V1Affinity(...),
    >>>     node_name="name",
    >>>     service_account_name="name",
    >>>     host_aliases=k8s_schemas.V1HostAlias(...),
    >>>     security_context=k8s_schemas.V1PodSecurityContext(...),
    >>>     image_pull_secrets=["secret1", "secret2", ...],
    >>>     host_network=False,
    >>>     host_pid=False,
    >>>     dns_policy="Default",
    >>>     dns_config=k8s_schemas.V1PodDNSConfig(...),
    >>>     scheduler_name="name",
    >>>     priority_class_name="name",
    >>>     priority=0,
    >>>     restart_policy="Never",
    >>> )
    ```

    ## Fields

    ### labels

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/)  # noqa

    > Labels are key/value pairs that are attached to objects, such as pods.
    > Labels are intended to be used to specify identifying attributes of objects that
    > are meaningful and relevant to users, but do not directly imply semantics to the core system.

    Polyaxon injects several labels to all operations it manages,
    users can leverage those labels or extend them.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   labels:
    >>>     key1: "label1"
    >>>     key2: "label2"
    ```

    ### annotations

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/overview/working-with-objects/annotations/)  # noqa

    > You can use Kubernetes annotations to attach arbitrary non-identifying metadata to objects.
    > Clients such as tools and libraries can retrieve this metadata.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   annotations:
    >>>     key1: "value1"
    >>>     key2: "value2"
    ```

    ### nodeSelector

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#nodeselector)  # noqa

    > nodeSelector is the simplest recommended form of node selection constraint.
    > nodeSelector is a field of PodSpec. It specifies a map of key-value pairs.
    > For the pod to be eligible to run on a node, the node must have each of
    > the indicated key-value pairs as labels (it can have additional labels as well).
    > The most common usage is one key-value pair.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   nodeSelector:
    >>>     node_label: node_value
    ```

    ### affinity

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#affinity-and-anti-affinity)  # noqa

    > The affinity/anti-affinity feature, greatly expands the types of constraints you can express.

    The affinity to use for scheduling the job.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   affinity:
    >>>     podAffinity:
    >>>       preferredDuringSchedulingIgnoredDuringExecution:
    >>>         ...
    ```


    ### tolerations

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/scheduling-eviction/taint-and-toleration/)  # noqa

    > Tolerations are applied to pods, and allow (but do not require)
    > the pods to schedule onto nodes with matching taints.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   tolerations:
    >>>     - key: "key"
    >>>       operator: "Exists"
    >>>       effect: "NoSchedule"
    ```

    ### nodeName

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/#nodename)  # noqa

    > nodeName is the simplest form of node selection constraint,
    > but due to its limitations it is typically not used. nodeName is a field of PodSpec.
    > If it is non-empty, the scheduler ignores the pod and the kubelet running on the named
    > node tries to run the pod. Thus, if nodeName is provided in the PodSpec,
    > it takes precedence over the above methods for node selection.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   nodeName: kube-01
    ```

    ### serviceAccountName

    From [Kubernetes docs](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/)  # noqa

    > A service account provides an identity for processes that run in a Pod.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   serviceAccountName: build-robot
    ```

    In order for the custom service account to function correctly
    with Polyaxon sidecars/initializers, we recommend to include these rules in your custom service accounts:

    ```yaml
    >>> rules:
    >>>   - apiGroups: [""]
    >>>     resources: ["pods", "services", "events", "pods/status", "pods/log"]
    >>>     verbs: ["get", "watch", "list"]
    >>>   - apiGroups: ["metrics.k8s.io"]
    >>>     resources: ["pods"]
    >>>     verbs: ["get", "list", "watch"]
    >>>   - apiGroups: ["polyaxon.com"]
    >>>     resources: ["clusters" , "jobs", "kfjobs", "services"]
    >>>     verbs: ["get", "watch", "list"]
    ```

    ### hostAliases

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/services-networking/add-entries-to-pod-etc-hosts-with-host-aliases/)  # noqa

    > Adding entries to a Pod’s /etc/hosts file provides Pod-level override of hostname resolution
    > when DNS and other options are not applicable. In 1.7,
    > users can add these custom entries with the HostAliases field in PodSpec.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   hostAliases:
    >>>   - ip: "127.0.0.1"
    >>>     hostnames:
    >>>     - "foo.local"
    >>>     - "bar.local"
    ```


    ### securityContext

    From [Kubernetes docs](https://kubernetes.io/docs/tasks/configure-pod-container/security-context/)  # noqa

    > A security context defines privilege and access control settings for a Pod or Container.

    This is the Pod security context, it applies to all containers of the Pod.
    Container-only settings, such as `privileged`, `capabilities`,
    `allowPrivilegeEscalation` and `readOnlyRootFilesystem`,
    go in the container's `securityContext`.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   securityContext:
    >>>     runAsUser: 1000
    >>>     runAsGroup: 3000
    >>>     runAsNonRoot: true
    >>>     fsGroup: 2000
    ```

    ### imagePullSecrets

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/containers/images/#specifying-imagepullsecrets-on-a-pod)  # noqa

    > ImagePullSecrets is a list of references to secrets in the same namespace
    > to use for pulling any images in pods that reference this ServiceAccount.
    > ImagePullSecrets are distinct from Secrets because Secrets can be mounted in the pod,
    > but ImagePullSecrets are only accessed by the kubelet.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   imagePullSecrets: ['secret1', 'secret2']
    ```

    ### hostNetwork

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/policy/pod-security-policy/#host-namespaces)  # noqa

    > Controls whether the pod may use the node network namespace.
    > Gives the pod access to the loopback device, services listening on localhost,
    > and could be used to snoop on network activity of other pods on the same node.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   hostNetwork: false
    ```

    ### hostPID

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/policy/pod-security-policy/#host-namespaces)  # noqa

    > Controls whether the pod containers can share the host process ID namespace.
    > Note that when paired with ptrace this can be used to escalate privileges outside
    > of the container (ptrace is forbidden by default).

    ```yaml
    >>> environment:  # or kubernetes
    >>>   hostPID: false
    ```

    ### dnsPolicy

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/#pods-dns-policy)  # noqa

    > Set DNS policy for the pod.
    > Defaults to "ClusterFirst".
    > Valid values are 'ClusterFirstWithHostNet', 'ClusterFirst', 'Default' or 'None'.
    > DNS parameters given in DNSConfig will be merged with the policy selected with DNSPolicy.
    > To have DNS options set along with hostNetwork, you have to specify DNS policy
    > explicitly to 'ClusterFirstWithHostNet'.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   dnsPolicy: ClusterFirst
    ```

    ### dnsConfig

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/services-networking/dns-pod-service/#pods-dns-config)  # noqa

    > Pod’s DNS Config allows users more control on the DNS settings for a Pod.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   dnsConfig:
    >>>     nameservers:
    >>>       - 1.2.3.4
    >>>     searches:
    >>>       - ns1.svc.cluster-domain.example
    >>>       - my.dns.search.suffix
    >>>     options:
    >>>       - name: ndots
    >>>         value: "2"
    >>>       - name: edns0
    ```

    ### schedulerName

    From [Kubernetes docs](https://kubernetes.io/docs/tasks/administer-cluster/configure-multiple-schedulers/)  # noqa

    > If specified, the pod will be dispatched by the specified scheduler.
    > Or it will be dispatched by workflow scope scheduler if specified.
    > If neither specified, the pod will be dispatched by default scheduler.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   schedulerName: default-scheduler
    ```

    ### priorityClassName

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/configuration/pod-priority-preemption/)  # noqa

    > Pods can have priority.
    > Priority indicates the importance of a Pod relative to other Pods.
    > If a Pod cannot be scheduled, the scheduler tries to preempt (evict)
    > lower priority Pods to make scheduling of the pending Pod possible.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   priorityClassName: high
    ```

    ### priority

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/configuration/pod-priority-preemption/)  # noqa

    > Pods can have priority.
    > Priority indicates the importance of a Pod relative to other Pods.
    > If a Pod cannot be scheduled, the scheduler tries to preempt (evict)
    > lower priority Pods to make scheduling of the pending Pod possible.

    ```yaml
    >>> environment:  # or kubernetes
    >>>   priority: 10
    ```

    ### restartPolicy

    From [Kubernetes docs](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/#restart-policy)  # noqa

    > A PodSpec has a restartPolicy field with possible values Always, OnFailure, and Never.
    > The default value is Always.


    ```yaml
    >>> environment:  # or kubernetes
    >>>   restartPolicy: Never
    ```
    """

    _IDENTIFIER = "environment"
    _SWAGGER_FIELDS = [
        "affinity",
        "tolerations",
        "securityContext",
        "hostAliases",
        "dnsConfig",
    ]

    labels: Optional[Dict[StrictStr, GenericStr]] = None
    annotations: Optional[Dict[StrictStr, GenericStr]] = None
    node_selector: Optional[Dict[StrictStr, GenericStr]] = Field(
        alias="nodeSelector", default=None
    )
    affinity: Optional[Union[k8s_schemas.V1Affinity, Dict]] = None
    tolerations: Optional[List[Union[k8s_schemas.V1Toleration, Dict]]] = None
    node_name: Optional[StrictStr] = Field(alias="nodeName", default=None)
    service_account_name: Optional[StrictStr] = Field(
        alias="serviceAccountName", default=None
    )
    host_aliases: Optional[List[k8s_schemas.V1HostAlias]] = Field(
        alias="hostAliases", default=None
    )
    security_context: Optional[Union[k8s_schemas.V1PodSecurityContext, Dict]] = Field(
        alias="securityContext", default=None
    )
    image_pull_secrets: Optional[List[StrictStr]] = Field(
        alias="imagePullSecrets", default=None
    )
    host_network: Optional[bool] = Field(alias="hostNetwork", default=None)
    host_pid: Optional[bool] = Field(alias="hostPID", default=None)
    dns_policy: Optional[StrictStr] = Field(alias="dnsPolicy", default=None)
    dns_config: Optional[k8s_schemas.V1PodDNSConfig] = Field(
        alias="dnsConfig", default=None
    )
    scheduler_name: Optional[StrictStr] = Field(alias="schedulerName", default=None)
    priority_class_name: Optional[StrictStr] = Field(
        alias="priorityClassName", default=None
    )
    priority: Optional[int] = None
    restart_policy: Optional[
        Literal["Always", "OnFailure", "Never", "ExitCode"]
    ] = Field(alias="restartPolicy", default=None)  # fmt: skip

    @field_validator("affinity", **validation_always, **validation_before)
    def validate_affinity(cls, v):
        return k8s_validation.validate_k8s_affinity(v)

    @field_validator("tolerations", **validation_always, **validation_before)
    def validate_tolerations(cls, v):
        if not v:
            return v
        if not isinstance(v, list):
            raise ValueError("`tolerations` expects a list.")
        return [k8s_validation.validate_k8s_toleration(vi) for vi in v]

    @field_validator("host_aliases", **validation_always, **validation_before)
    def validate_host_aliases(cls, v):
        if not v:
            return v
        if not isinstance(v, list):
            raise ValueError("`hostAliases` expects a list.")
        return [k8s_validation.validate_k8s_host_alias(vi) for vi in v]

    @field_validator("security_context", **validation_always, **validation_before)
    def validate_security_context(cls, v):
        if not v:
            return v
        return k8s_validation.validate_k8s_pod_security_context(v)

    @field_validator("dns_config", **validation_always, **validation_before)
    def validate_dns_config(cls, v):
        if not v:
            return v
        return k8s_validation.validate_k8s_pod_dns_config(v)


# The newer name, like `kubernetes` for `environment`
V1Kubernetes = V1Environment


class KubernetesSectionMixin(BaseSchemaModel):
    """`environment` is the older name of `kubernetes`. Files and compiled runs keep
    the name they use, and `kubernetes` wins when layers use different names.
    """

    @field_validator(
        "environment", "kubernetes", check_fields=False, **validation_after
    )
    @classmethod
    def validate_one_section(cls, value, info):
        other = "kubernetes" if info.field_name == "environment" else "environment"
        if value is not None and info.data.get(other) is not None:
            raise ValueError(
                "`kubernetes` and `environment` are the same section, set only one."
            )
        return value

    def get_kubernetes(self):
        """The section, under either name."""
        return self.kubernetes or self.environment

    def _use_kubernetes(self):
        section, self.environment = self.environment, None
        self.model_fields_set.discard("environment")
        self.kubernetes = section
        return self

    @classmethod
    def patch_obj(cls, config, values, strategy=None, **kwargs):
        if config.environment and getattr(values, "kubernetes", None):
            config._use_kubernetes()
        elif config.kubernetes and getattr(values, "environment", None):
            values = values.model_copy()._use_kubernetes()
        return super().patch_obj(config, values, strategy, **kwargs)
