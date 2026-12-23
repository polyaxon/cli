from typing import List, Optional, Union

from clipped.compact.pydantic import (
    StrictStr,
    field_validator,
    validation_always,
    validation_before,
)
from clipped.types.ref_or_obj import IntOrRef, RefField
from polyaxon._flow.environment import V1Environment
from polyaxon._flow.init import V1Init
from polyaxon._flow.run.container_shortcuts import (
    CmdShortcut,
    ContainerShortcutsMixin,
    EnvShortcut,
    ResourcesShortcut,
)
from polyaxon._flow.run.resources import V1RunResources
from polyaxon._k8s import k8s_schemas, k8s_validation


class V1KFReplica(ContainerShortcutsMixin):
    """Kubeflow-Replica provides an interface to define a replica for
    TFJob/MPIJob/PytorchJob.

    Args:
        replicas: int
        environment: [V1Environment](/docs/references/polyaxonfile/specification/environment/), optional
        kubernetes: [V1Kubernetes](/docs/references/polyaxonfile/specification/environment/), optional
        connections: List[str], optional
        volumes: List[[Kubernetes Volume](https://kubernetes.io/docs/concepts/storage/volumes/)],
             optional
        init: List[[V1Init](/docs/references/polyaxonfile/specification/init/)], optional
        sidecars: List[[sidecar containers](/docs/references/polyaxonfile/specification/sidecars/)],
             optional
        container: [Kubernetes Container](https://kubernetes.io/docs/concepts/containers/)
        cmd: Union[str, List[str]], optional
        env: Dict[str, str], optional
        resources: Dict[str, Union[str, int, float]], optional

    ## YAML usage

    ```yaml
    >>> worker:
    >>>   replicas: 2
    >>>   environment:  # or kubernetes
    >>>   connections:
    >>>   volumes:
    >>>   init:
    >>>   sidecars:
    >>>   container:
    >>>   cmd:
    >>>   env:
    >>>   resources:
    ```

    ## Python usage

    ```python
    >>> from polyaxon.schemas import V1Environment, V1Init, V1KFReplica
    >>> from polyaxon import k8s
    >>> replica = V1KFReplica(
    >>>     replicas=2,
    >>>     environment=V1Environment(...),  # or kubernetes=V1Kubernetes(...)
    >>>     connections=["connection-name1"],
    >>>     volumes=[k8s.V1Volume(...)],
    >>>     init=[V1Init(...)],
    >>>     sidecars=[k8s.V1Container(...)],
    >>>     container=k8s.V1Container(...),
    >>> )
    ```

    ## Fields

    ### replicas

    The number of processes of this replica type.

    ```yaml
    >>> worker:
    >>>   replicas: 2
    ```

    ### kubernetes / environment

    Optional [environment section](/docs/references/polyaxonfile/specification/environment/),
    it provides a way to inject pod related information.

    `kubernetes` and `environment` are two names for the same section, use one of them.
    `kubernetes` is available in Polyaxon 2.23.0 and later.

    ```yaml
    >>> worker:
    >>>   environment:  # or kubernetes
    >>>     labels:
    >>>        key1: "label1"
    >>>        key2: "label2"
    >>>      annotations:
    >>>        key1: "value1"
    >>>        key2: "value2"
    >>>      nodeSelector:
    >>>        node_label: node_value
    >>>      ...
    >>>  ...
    ```

    ### connections

    A list of [connection names](/docs/setup/connections/overview/) to resolve for the job.

    <blockquote className="light">
    If you are referencing a connection it must be configured.
    All referenced connections will be checked:

     * If they are accessible in the context of the project of this run

     * If the user running the operation can have access to those connections
    </blockquote>

    After checks, the connections will be resolved and inject any volumes, secrets, configMaps,
    environment variables for your main container to function correctly.

    ```yaml
    >>> worker:
    >>>   connections: [connection1, connection2]
    ```

    ### volumes

    A list of [Kubernetes Volumes](https://kubernetes.io/docs/concepts/storage/volumes/)
    to resolve and mount for your jobs.

    This is an advanced use-case where configuring a connection is not an option.

    When you add a volume you need to mount it manually to your container(s).

    ```yaml
    >>> worker:
    >>>   volumes:
    >>>     - name: volume1
    >>>       persistentVolumeClaim:
    >>>         claimName: pvc1
    >>>   ...
    >>>   container:
    >>>     name: myapp-container
    >>>     image: busybox:1.28
    >>>     command: ['sh', '-c', 'echo custom init container']
    >>>     volumeMounts:
    >>>     - name: volume1
    >>>       mountPath: /mnt/vol/path
    ```

    ### init

    A list of [init handlers and containers](/docs/references/polyaxonfile/specification/init/)
    to resolve for the job.

    <blockquote className="light">
    If you are referencing a connection it must be configured.
    All referenced connections will be checked:

     * If they are accessible in the context of the project of this run

     * If the user running the operation can have access to those connections
    </blockquote>

    ```yaml
    >>> worker:
    >>>   init:
    >>>     - artifacts:
    >>>         dirs: ["path/on/the/default/artifacts/store"]
    >>>     - connection: gcs-large-datasets
    >>>       artifacts:
    >>>         dirs: ["data"]
    >>>       container:
    >>>         resources:
    >>>           requests:
    >>>             memory: "256Mi"
    >>>             cpu: "500m"
    >>>     - container:
    >>>       name: myapp-container
    >>>       image: busybox:1.28
    >>>       command: ['sh', '-c', 'echo custom init container']
    ```

    ### sidecars


    A list of [sidecar containers](/docs/references/polyaxonfile/specification/sidecars/)
    that will be used as sidecars.

    ```yaml
    >>> worker:
    >>>   sidecars:
    >>>     - name: sidecar2
    >>>       image: busybox:1.28
    >>>       command: ['sh', '-c', 'echo sidecar2']
    >>>     - name: sidecar1
    >>>       image: busybox:1.28
    >>>       command: ['sh', '-c', 'echo sidecar1']
    >>>       resources:
    >>>         requests:
    >>>           memory: "128Mi"
    >>>           cpu: "500m"
    ```

    ### container

    The [main Kubernetes Container](https://kubernetes.io/docs/concepts/containers/)
    that will run your experiment training or data processing logic.

    ```yaml
    >>> worker:
    >>>   init:
    >>>     - connection: my-code-repo
    >>>   container:
    >>>     name: tensorflow:2.1
    >>>     command: ["python", "/plx-context/artifacts/my-code-repo/model.py"]
    ```

    ### cmd

    > **Note**: Available in Polyaxon 2.21.0 and later.

    A string or a list of shell lines for this role's main container, lowered with the
    rules of the root [`cmd` shortcut](/docs/references/polyaxonfile/specification/shortcuts/#cmd).

    ```yaml
    >>> worker:
    >>>   container:
    >>>     image: python:3.12-slim
    >>>   cmd:
    >>>     - pip install -r requirements.txt
    >>>     - python train.py
    ```

    ### env

    > **Note**: Available in Polyaxon 2.21.0 and later.

    A mapping of names to string values for this role's main container, merged with the
    rules of the root [`env` shortcut](/docs/references/polyaxonfile/specification/shortcuts/#env).

    ```yaml
    >>> ps:
    >>>   env:
    >>>     ROLE: ps
    ```

    ### resources

    > **Note**: Available in Polyaxon 2.21.0 and later.

    Requests and limits for this role's main container, with the rules of the root
    [`resources` shortcut](/docs/references/polyaxonfile/specification/shortcuts/#resources).
    Templated quantities stay in `container.resources`.

    ```yaml
    >>> ps:
    >>>   resources:
    >>>     cpu: 4
    >>>     memory: 8Gi
    >>> worker:
    >>>   resources:
    >>>     cpu: "2..4"
    >>>     gpu: 1
    ```

    `cmd`, `env` and `resources` apply to this role only, with this `run`, before the root
    shortcuts and the `runPatch` of the same file. Root shortcuts apply to every role;
    a `runPatch` can target one role, for example `runPatch.ps.env`. Compiled operations
    contain only the resulting container fields.
    """

    _IDENTIFIER = "replica"
    _SWAGGER_FIELDS = ["volumes", "sidecars", "container"]
    _CUSTOM_DUMP_FIELDS = {"environment", "kubernetes"}

    replicas: Optional[IntOrRef] = None
    environment: Optional[Union[V1Environment, RefField]] = None
    kubernetes: Optional[Union[V1Environment, RefField]] = None
    connections: Optional[Union[List[StrictStr], RefField]] = None
    volumes: Optional[Union[List[k8s_schemas.V1Volume], RefField]] = None
    init: Optional[Union[List[V1Init], RefField]] = None
    sidecars: Optional[Union[List[k8s_schemas.V1Container], RefField]] = None
    container: Optional[Union[k8s_schemas.V1Container, RefField]] = None
    cmd: Optional[CmdShortcut] = None
    env: Optional[EnvShortcut] = None
    resources: Optional[ResourcesShortcut] = None

    @field_validator("volumes", **validation_always, **validation_before)
    def validate_volumes(cls, v):
        if not v:
            return v
        if not isinstance(v, list):
            raise ValueError("`volumes` expects a list.")
        return [k8s_validation.validate_k8s_volume(vi) for vi in v]

    @field_validator("sidecars", **validation_always, **validation_before)
    def validate_helper_containers(cls, v):
        if not v:
            return v
        if not isinstance(v, list):
            raise ValueError("`sidecars` expects a list.")
        return [k8s_validation.validate_k8s_container(vi) for vi in v]

    @field_validator("container", **validation_always, **validation_before)
    def validate_container(cls, v):
        return k8s_validation.validate_k8s_container(v)

    def get_resources(self):
        resources = V1RunResources()
        for i in range(self.replicas or 1):
            resources += V1RunResources.from_container(self.container)

        return resources

    def get_all_containers(self):
        return [self.container] if self.container else []

    def get_all_connections(self):
        return self.connections or []

    def get_all_init(self):
        return self.init or []
