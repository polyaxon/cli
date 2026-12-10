from typing import List, Optional, Union

from clipped.compact.pydantic import Field, StrictStr
from clipped.types.ref_or_obj import BoolOrRef, RefField

from polyaxon._auxiliaries.sidecar import V1PolyaxonSidecarContainer
from polyaxon._flow.notifications import V1Notification
from polyaxon._schemas.base import BaseSchemaModel


def is_plugin_enabled(value) -> bool:
    """Unset and `false` disable a plugin; `true` and references enable it."""
    return value is not None and value is not False


class V1Plugins(BaseSchemaModel):
    """Plugins section provides a way to customize extra Polyaxon utilities.

    By default, Polyaxon injects some information for example an auth context
    and triggers some mechanisms for collecting logs and outputs.

    Plugins section provides more control to the end user to enable/disable some of these utilities.

    Args:
        auth: bool, optional, default: True
        docker: bool, optional, default: False
        shm: bool, optional, default: True
        tmux: bool, optional, default: False
        sandbox: bool, optional, default: False
        ssh: bool, optional, default: False
        mount_artifacts_store: bool, optional, default: True
        collect_artifacts: bool, optional, default: True
        collect_logs: bool, optional, default: True
        collect_resources: bool, optional, default: True
        collect_resources_detailed: bool, optional, default: False
        sync_statuses: bool, optional, default: True
        auto_resume: bool, optional, default: True
        external_host: bool, optional, default: False
        log_level: str, optional
        sidecar: V1PolyaxonSidecarContainer, optional

    ## YAML usage

    ```yaml
    >>> plugins:
    >>>   auth:
    >>>   docker:
    >>>   shm:
    >>>   tmux:
    >>>   sandbox:
    >>>   ssh:
    >>>   mountArtifactsStore:
    >>>   collectArtifacts:
    >>>   collectLogs:
    >>>   collectResources:
    >>>   collectResourcesDetailed:
    >>>   syncStatuses:
    >>>   autoResume:
    >>>   externalHost:
    >>>   logLevel:
    >>>   sidecar:
    ```

    ## Python usage

    ```python
    >>> from polyaxon.schemas import V1Plugins
    >>> plugins = V1Plugins(
    >>>     auth=False,
    >>>     docker=True,
    >>>     shm=True,
    >>>     tmux=True,
    >>>     sandbox=True,
    >>>     ssh=True,
    >>>     mount_artifacts_store=True,
    >>>     collect_artifacts=False,
    >>>     collect_logs=False,
    >>>     collect_resources=False,
    >>>     collect_resources_detailed=False,
    >>>     sync_statuses=True,
    >>>     auto_resume=False,
    >>>     external_host=False,
    >>>     log_level="INFO",
    >>> )
    ```

    ## Fields

    ### auth

    <blockquote className="light">
    This plugin is enabled by default in Polyaxon deployments with user management.
    </blockquote>

    By default, Polyaxon will create an auth context for each operation, this removes the overhead
    to think about how you can pass tokens to your runs,
    or the need to create secrets to load the token from during the run time.

    The auth context that Polyaxon provides is not only specific to the user who
    executed the run, but it also impersonates similar user access rights, it has the same scopes
    and restrictions the user usually has within the context of the project
    managing the run.
    This is important to make sure the API calls made during the run
    by the user's code have the right access to the resources requested.

    Oftentimes, users might not need to use an authenticated client inside their containers,
    in that case they can disable this plugin.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   auth: false
    ```

    ### docker

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    This plugin exposes a docker socket volume to your run container.

    N.B. use this plugin carefully, you might also need to check with your devops
    team before using it, it requires docker.sock of the host to be mounted
    which is often rejected by OPA.

    To enable this plugin:

    ```yaml
    >>> plugins:
    >>>   docker: true
    ```

    ### shm

    <blockquote className="light">This plugin is enabled by default.</blockquote>

    This plugin mounts an tmpfs volume to /dev/shm.
    This will set /dev/shm size to half of the RAM of node.
    By default, /dev/shm is very small, only 64MB.
    Some experiments/jobs will fail due to the lack of shared memory,
    such as some experiments running on Pytorch.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   shm: false
    ```

    ### tmux

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    This plugin ships a statically-linked `tmux` into the user container so
    that the in-cluster shell session opened by `polyaxon ops shell` can attach
    to a persistent terminal. Without it, `shell` falls back to `/bin/bash` and
    the session ends as soon as the websocket disconnects.

    To enable this plugin:

    ```yaml
    >>> plugins:
    >>>   tmux: true
    ```

    ### sandbox

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    This plugin enables the sandbox daemon for programmatic exec, filesystem,
    and PTY access from SDKs, agents, and UIs.

    Sandbox is supported for service runs only. When enabled, Polyaxon wraps the
    main container command with `/opt/polyaxon/bin/bootstrap-sandbox.sh`. If no
    command is provided, `plx-exec` runs as PID 1. If a workload is needed, set
    an explicit `command`; args without command are not supported in v0. The
    user image must provide `/bin/sh`.

    To enable this plugin:

    ```yaml
    >>> plugins:
    >>>   sandbox: true
    ```

    ### ssh

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    This plugin enables SSH access to a service run for local development tools
    such as OpenSSH, VS Code Remote SSH, JetBrains Gateway, SFTP, SCP, and rsync.

    SSH is supported for service runs only. When enabled, Polyaxon injects the
    OpenSSH runtime into the user container, starts `sshd`, and exposes the SSH
    port through the service. In this version, the CLI prepares access and
    tunnels the SSH connection through the sandbox transport, so SSH-enabled
    runs also need the sandbox control plane to be reachable.

    To enable this plugin:

    ```yaml
    >>> plugins:
    >>>   ssh: true
    ```

    ### mountArtifactsStore

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    this plugin allows to request the default artifacts store and mount it to the main container
    without adding the connection reference name to the `connections` section.

    This is usually very useful than setting the `connections` section as it make the component
    more generic and will not break if the artifacts store name changes.

    ### collectArtifacts

    <blockquote className="light">This plugin is enabled by default.</blockquote>

    By default, Polyaxon will collect all artifacts and outputs that you share in the
    `plx-context/artifacts/run-uuid/outputs` to the default artifacts store
    that you configured during the deployment.

    This plugin is important if you want to have an agnostic code to the
    type of storage backend your are using, by changing the environment variable
    you can test your code with `tmp` file locally and the artifacts path in production.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   collectArtifacts: false
    ```

    Sometimes you might want to access the artifacts path in your polyaxonfile,
    Polyaxon expose a [context](/docs/references/polyaxonfile/context/overview/) that get resolved during
    the compilation time, you can just use `{{ globals.run_artifacts_path }}`
    global variable and it will be resolved automatically.

    Example:

    <LangTabs items={["Short Polyaxonfile", "Full Polyaxonfile"]}>

    <Tab>

    ```yaml
    >>> cmd: cp /some/know/path/file "{{ globals.run_artifacts_path }}/file"
    ```

    </Tab>

    <Tab>

    ```yaml
    >>> run:
    >>>   kind: job
    >>>   container:
    >>>     command: [cp, /some/know/path/file, "{{ globals.run_artifacts_path }}/file"]
    ```

    </Tab>

    </LangTabs>

    For more information about the context, please check [context](/docs/references/polyaxonfile/context/overview/)

    ### collectLogs

    <blockquote className="light">This plugin is enabled by default.</blockquote>

    By default, Polyaxon will collect all logs related to your runs before deleting
    the resource on the clusters. This ensures that your cluster(s) are kept clean and no resources
    are actively putting pressure on the API server.

    Sometimes you might want to avoid collecting logs for some runs, for example test or debug jobs.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   collectLogs: false
    ```

    ### collectResources

    <blockquote className="light">This plugin is enabled by default.</blockquote>

    By default, Polyaxon will collect all Mem/CPU/GPU resources
    for your runs that use the python client.

    Sometimes you might want to avoid collecting this information for some runs,
    for example test or debug jobs.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   collectResources: false
    ```

    ### collectResourcesDetailed

    <blockquote className="light">This plugin is disabled by default.</blockquote>

    On Linux, the python client also logs a small set of container-aware resources
    next to the Mem/CPU/GPU metrics: the cgroup memory percent and OOM kills,
    the cgroup cpu throttling, the `/dev/shm` usage, and the number of child
    processes stuck in disk sleep. This covers the usual reasons a run is
    OOM-killed, throttled, or stalled inside a pod, which the host level
    Mem/CPU metrics do not show.

    Enable this plugin to also log the detailed breakdown: cgroup memory current/max/shmem,
    cpu quota and throttled periods, `/dev/shm` total/used, the process rss split,
    threads and file descriptors, and the children's rss.

    To enable this plugin:

    ```yaml
    >>> plugins:
    >>>   collectResourcesDetailed: true
    ```

    ### autoResume

    <blockquote className="light">This plugin is enabled by default.</blockquote>

    By default, Polyaxon will resume from collecting metrics/outputs/artifacts
    if a run fails and retries or if the user resume a run.

    To disable this plugin:

    ```yaml
    >>> plugins:
    >>>   autoResume: false
    ```

    ### externalHost
    <blockquote className="light">Default is False.</blockquote>
    In some edge cases where the auxiliaries and/or the main container cannot reach the API/Streams
    services via the internal networking interface, you can enable this flag to tell Polyaxon
    resolve the external host instead of the default behavior with the in-cluster host.

    ```yaml
    >>> plugins:
    >>>   externalHost: true
    ```

    ### logLevel

    <blockquote className="light">Default is None.</blockquote>

    If you want to control the log level of your runs in a similar way locally and on the cluster,
    you can either use env vars or this plugin to share the same log level with all containers
    running in your operation.

    ```yaml
    >>> plugins:
    >>>   logLevel: warning
    ```

    ### sidecar

    <blockquote className="light">Default is None.</blockquote>

    To override the default global sidecar configuration.

    ```yaml
    >>> plugins:
    >>>   sidecar:
    >>>     syncInterval: 60
    ```
    """

    _IDENTIFIER = "plugins"

    auth: Optional[BoolOrRef] = None
    docker: Optional[BoolOrRef] = None
    shm: Optional[BoolOrRef] = None
    tmux: Optional[BoolOrRef] = None
    sandbox: Optional[BoolOrRef] = None
    ssh: Optional[BoolOrRef] = None
    mount_artifacts_store: Optional[BoolOrRef] = Field(
        alias="mountArtifactsStore", default=None
    )
    collect_artifacts: Optional[BoolOrRef] = Field(
        alias="collectArtifacts", default=None
    )
    collect_logs: Optional[BoolOrRef] = Field(alias="collectLogs", default=None)
    collect_resources: Optional[BoolOrRef] = Field(
        alias="collectResources", default=None
    )
    collect_resources_detailed: Optional[BoolOrRef] = Field(
        alias="collectResourcesDetailed", default=None
    )
    sync_statuses: Optional[BoolOrRef] = Field(alias="syncStatuses", default=None)
    auto_resume: Optional[BoolOrRef] = Field(alias="autoResume", default=None)
    log_level: Optional[StrictStr] = Field(alias="logLevel", default=None)
    external_host: Optional[BoolOrRef] = Field(alias="externalHost", default=None)
    sidecar: Optional[Union[V1PolyaxonSidecarContainer, RefField]] = None
    notifications: Optional[Union[List[V1Notification], RefField]] = None

    @classmethod
    def get_or_create(
        cls, config: Optional["V1Plugins"], auth: bool = False
    ) -> "V1Plugins":
        if not config:
            config = cls(auth=auth)
        else:
            config = config.model_copy()
        config.set_auth(default=auth)
        config.set_docker()
        config.set_shm()
        config.set_mount_artifacts_store()
        config.set_collect_artifacts()
        config.set_collect_logs()
        config.set_collect_resources()
        config.set_collect_resources_detailed()
        config.set_sync_statuses()
        config.set_auto_resume()
        config.set_external_host()
        config.set_tmux()
        config.set_sandbox()
        config.set_ssh()
        return config

    @staticmethod
    def no_api():
        from polyaxon import settings

        return settings.CLIENT_CONFIG.no_api

    def set_auth(self, default: bool = False):
        if self.no_api():
            self.auth = False
        elif self.auth is None:
            self.auth = default

    def set_docker(self, default: bool = False):
        if self.docker is None:
            self.docker = default

    def set_shm(self, default: bool = True):
        if self.shm is None:
            self.shm = default

    def set_mount_artifacts_store(self, default: bool = False):
        if self.mount_artifacts_store is None:
            self.mount_artifacts_store = default

    def set_collect_artifacts(self, default: bool = True):
        if self.no_api():
            self.collect_artifacts = False
        elif self.collect_artifacts is None:
            self.collect_artifacts = default

    def set_collect_logs(self, default: bool = True):
        if self.no_api():
            self.collect_logs = False
        elif self.collect_logs is None:
            self.collect_logs = default

    def set_collect_spec(self, default: bool = True):
        if self.no_api():
            self.collect_spec = False
        elif self.collect_spec is None:
            self.collect_spec = default

    def set_collect_resources(self, default: bool = True):
        if self.no_api():
            self.collect_resources = False
        elif self.collect_resources is None:
            self.collect_resources = default

    def set_collect_resources_detailed(self, default: bool = False):
        if self.no_api():
            self.collect_resources_detailed = False
        elif self.collect_resources_detailed is None:
            self.collect_resources_detailed = default

    def set_sync_statuses(self, default: bool = True):
        if self.no_api():
            self.sync_statuses = False
        elif self.sync_statuses is None:
            self.sync_statuses = default

    def set_auto_resume(self, default: bool = True):
        if self.no_api():
            self.auto_resume = False
        elif self.auto_resume is None:
            self.auto_resume = default

    def set_external_host(self, default: bool = False):
        if self.external_host is None:
            self.external_host = default

    def set_tmux(self, default: bool = False):
        if self.tmux is None:
            self.tmux = default

    def set_sandbox(self, default: bool = False):
        if self.sandbox is None:
            self.sandbox = default

    def set_ssh(self, default: bool = False):
        if self.ssh is None:
            self.ssh = default
