class Sections:
    VERSION = "version"
    KIND = "kind"
    NAME = "name"
    COST = "cost"
    DESCRIPTION = "description"
    TAGS = "tags"
    IS_APPROVED = "isApproved"
    IS_PRESET = "isPreset"
    PRESETS = "presets"
    PATCH_STRATEGY = "patchStrategy"
    TEMPLATE = "template"
    QUEUE = "queue"
    CACHE = "cache"
    PLUGINS = "plugins"
    NAMESPACE = "namespace"
    BUILD = "build"
    HOOKS = "hooks"
    EVENTS = "events"
    TERMINATION = "termination"
    INPUTS = "inputs"
    OUTPUTS = "outputs"
    CONTEXTS = "contexts"
    PARAMS = "params"
    STRICT_PARAMS = "strictParams"
    CONNECTIONS = "connections"
    RUN = "run"
    CONTAINER = "container"
    CMD = "cmd"
    ENV = "env"
    RESOURCES = "resources"
    DAG = "dag"
    SERVICE = "service"
    ENVIRONMENT = "environment"
    KUBERNETES = "kubernetes"
    INIT = "init"
    SIDECARS = "sidecars"
    VOLUMES = "volumes"
    RUN_PATCH = "runPatch"
    MATRIX = "matrix"
    JOINS = "joins"
    OPERATIONS = "operations"
    COMPONENTS = "components"
    SCHEDULE = "schedule"
    DEPENDENCIES = "dependencies"
    TRIGGER = "trigger"
    CONDITIONS = "conditions"
    SKIP_ON_UPSTREAM_SKIP = "skipOnUpstreamSkip"
    ALLOW_FAILURE = "allowFailure"
    HUB_REF = "hubRef"
    DAG_REF = "dagRef"
    PATH_REF = "pathRef"
    URL_REF = "urlRef"
    COMPONENT = "component"
    MOUNT = "mount"
    SYMLINK_MODE = "symlinkMode"

    SECTIONS = (
        VERSION,
        KIND,
        NAME,
        COST,
        DESCRIPTION,
        TAGS,
        IS_APPROVED,
        PARAMS,
        STRICT_PARAMS,
        IS_PRESET,
        PRESETS,
        PATCH_STRATEGY,
        TEMPLATE,
        CACHE,
        QUEUE,
        PLUGINS,
        NAMESPACE,
        BUILD,
        HOOKS,
        EVENTS,
        TERMINATION,
        CONNECTIONS,
        MATRIX,
        JOINS,
        OPERATIONS,
        SCHEDULE,
        DEPENDENCIES,
        TRIGGER,
        CONDITIONS,
        SKIP_ON_UPSTREAM_SKIP,
        ALLOW_FAILURE,
        HUB_REF,
        DAG_REF,
        PATH_REF,
        URL_REF,
        COMPONENT,
        INPUTS,
        OUTPUTS,
        CONTEXTS,
        RUN,
        CONTAINER,
        CMD,
        ENV,
        RESOURCES,
        DAG,
        SERVICE,
        ENVIRONMENT,
        KUBERNETES,
        INIT,
        SIDECARS,
        VOLUMES,
        RUN_PATCH,
        MOUNT,
        SYMLINK_MODE,
    )

    PARSING_SECTIONS = (
        IS_APPROVED,
        MATRIX,
        PRESETS,
        COST,
        QUEUE,
        CACHE,
        CONNECTIONS,
        PLUGINS,
        NAMESPACE,
        TERMINATION,
        SCHEDULE,
        TRIGGER,
        CONDITIONS,
        MOUNT,
        SKIP_ON_UPSTREAM_SKIP,
        PATCH_STRATEGY,
        "is_approved",
        "patch_strategy",
        "is_preset",
        "hub_ref",
        "dag_ref",
        "path_ref",
        "url_ref",
        "skip_on_upstream_skip",
    )

    REQUIRED_SECTIONS = (KIND,)
    OPERATORS = set([])

    # OPERATORS = {ForConfig.IDENTIFIER: ForConfig, IfConfig.IDENTIFIER: IfConfig}
