from contextlib import contextmanager
import copy
import functools
import inspect
import os
import sys
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from polyaxon import settings
from polyaxon._constants.globals import DEFAULT_UPLOADS_PATH
from polyaxon._contexts import paths as ctx_paths
from polyaxon._flow.component.component import V1Component
from polyaxon._flow.matrix.mapping import V1Mapping
from polyaxon._flow.plugins import V1Plugins, is_plugin_enabled
from polyaxon._functions.aio import Aio, AsyncInvocation, in_threads
from polyaxon._functions.artifact import Artifact
from polyaxon._functions.exceptions import ArgumentError, DefinitionError
from polyaxon._functions.mapping import get_items, get_results
from polyaxon._functions.operation import Invocation, Operation, Output
from polyaxon._functions.pipeline import is_recorded, local_call
from polyaxon._functions.runs import get_client
from polyaxon._functions.types import (
    EMPTY,
    RESULT,
    check_json,
    check_size,
    get_fields,
    get_hints,
    get_input,
    get_outputs,
    is_artifact_list,
)
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon._utils.cli_constants import DEFAULT_SYMLINK_MODE
from polyaxon.types import ARTIFACTS


WORKER_COMMAND = ["polyaxon", "fn", "worker"]
# The name the worker gives a script it loads by path.
SCRIPT_MODULE = "__polyaxon_fn__"
# Derived from the function, or they'd replace the worker entrypoint or component.
OWNED_FIELDS = {
    "kind",
    "run",
    "dag",
    "inputs",
    "outputs",
    "cmd",
    "params",
    "run_patch",
    "component",
    "hub_ref",
    "dag_ref",
    "url_ref",
    "path_ref",
}
# `runPatch` and `run_patch` both reach the model.
_FIELD_NAMES = {
    field.alias: name for name, field in V1Component.model_fields.items() if field.alias
}
# Each of these makes a service, which `@op` doesn't support yet.
SERVICE_FIELDS = {"ports", "service"}
# `matrix` makes a controller run that `.remote()` would wait on.
UNSUPPORTED_FIELDS = {"matrix"}
_REJECTED_PARAMS = {
    inspect.Parameter.VAR_POSITIONAL: "*args",
    inspect.Parameter.VAR_KEYWORD: "**kwargs",
    inspect.Parameter.POSITIONAL_ONLY: "positional-only parameters",
}


def op(fn: Optional[Callable] = None, /, **fields) -> Any:
    """Turns a module-level function into an `Op`: `@op` or `@op(**fields)`.

    `fields` are `V1Component` fields (existing models or dicts) plus `image` and
    `upload`.
    """

    def wrap(target: Callable) -> "Op":
        return Op(target, fields)

    return wrap(fn) if fn is not None else wrap


def get_ref(
    fn: Callable, root: Optional[str] = None, symlink_mode: Optional[str] = None
) -> str:
    """`module:qualname`, or `path/to/script.py:qualname` for a script.

    A script is `__main__` when launched, `__mp_main__` in a spawned process, or
    `SCRIPT_MODULE` when the worker loaded it, so a nested call in a script keeps
    the script's ref. A module launched with `python -m pkg.flow` keeps its import
    name. With `root`, the mounted code folder the worker imports from, the ref
    must resolve from it, through links that `symlink_mode` uploads.
    """
    module_name = fn.__module__
    module = sys.modules.get(module_name)
    path = getattr(module, "__file__", None)
    name = None
    if module_name not in ("__main__", "__mp_main__", SCRIPT_MODULE):
        name = module_name
    else:
        spec = getattr(module, "__spec__", None)
        if module_name != SCRIPT_MODULE and spec and spec.name != "__main__":
            name = spec.name
    if name:
        if root and path:
            _check_importable(name, _get_relpath(path, root, symlink_mode), root)
        return "{}:{}".format(name, fn.__qualname__)
    if not path:
        raise DefinitionError(
            "`{}` is defined in an interactive session; `@op` needs a module or "
            "a script.".format(fn.__qualname__)
        )
    relpath = _get_relpath(path, root, symlink_mode)
    if relpath is None:
        raise DefinitionError(
            "`{}` must be under {} to be referenced.".format(
                path,
                "the mounted `{}`".format(root) if root else "the working directory",
            )
        )
    return "{}:{}".format(relpath.replace(os.sep, "/"), fn.__qualname__)


def _get_relpath(
    path: str, root: Optional[str], symlink_mode: Optional[str]
) -> Optional[str]:
    """`path` below `root` by the names the upload keeps; without `root`, the real
    file below the working directory; None outside it.

    `sys.path` can name the root through a link (macOS `/var` is `/private/var`):
    the root is the first parent that resolves to it.
    """
    real_root = os.path.realpath(root or ".")
    # Without a mount, the image holds the code: name the file a link points to
    parent = os.path.abspath(path) if root else os.path.realpath(path)
    parts = []
    while os.path.realpath(parent) != real_root:
        parent, part = os.path.split(parent)
        if not part:
            return None
        parts.insert(0, part)
    if root:
        _check_links(
            path, parent, parts, real_root, symlink_mode or DEFAULT_SYMLINK_MODE
        )
    return os.path.join(*parts)


def _check_links(path: str, parent: str, parts: List[str], real_root: str, mode: str):
    """The upload follows links only in the resolve modes, and `resolve-safe`
    only to targets inside the root."""
    for i in range(len(parts)):
        link = os.path.join(parent, *parts[: i + 1])
        if not os.path.islink(link):
            continue
        target = os.path.realpath(link)
        inside = os.path.commonpath([target, real_root]) == real_root
        if mode == "resolve-all" or (mode == "resolve-safe" and inside):
            continue
        raise DefinitionError(
            "`{}` is under the symlink `{}`, which symlink mode `{}` doesn't "
            "upload; use `{}`.".format(
                path, link, mode, "resolve-safe" if inside else "resolve-all"
            )
        )


def _check_importable(name: str, relpath: Optional[str], root: str):
    module_path = os.path.splitext(relpath or "")[0].replace(os.sep, ".")
    if module_path not in (name, name + ".__init__"):
        raise DefinitionError(
            "`{}` can't be imported from the mounted `{}`; mount the folder that "
            "contains `{}`.".format(name, root, name.split(".")[0])
        )


def _get_plugin(plugins: Any, name: str) -> Any:
    if isinstance(plugins, dict):
        alias = V1Plugins.model_fields[name].alias
        return plugins.get(name, plugins.get(alias) if alias else None)
    return getattr(plugins, name, None)


def _expand_upload(fields: Dict[str, Any]) -> Dict[str, Any]:
    """`upload=True`: the folder `polyaxon run -u` uploads, as the first mount."""
    upload = fields.pop("upload", False)
    if not isinstance(upload, bool):
        raise DefinitionError("`upload` takes a bool, got `{!r}`.".format(upload))
    if upload:
        mounts = fields.get("mount") or []
        if not isinstance(mounts, list):
            raise DefinitionError("`mount` takes a list, got `{!r}`.".format(mounts))
        fields["mount"] = [".:{}".format(DEFAULT_UPLOADS_PATH)] + mounts
    return fields


def _get_code_mount(fields: Dict[str, Any]) -> Optional[V1Mount]:
    """The first mount holds the code; the others are data."""
    mounts = fields.get("mount")
    if not mounts:
        return None
    if not isinstance(mounts, list):
        raise DefinitionError("`mount` takes a list, got `{!r}`.".format(mounts))
    first = mounts[0]
    # `get_resolved_mount` passes anything that isn't a string through.
    if not isinstance(first, (str, dict, V1Mount)):
        raise DefinitionError(
            "Invalid mount `{!r}`: pass a path, a dict or a `V1Mount`.".format(first)
        )
    try:
        if isinstance(first, dict):
            first = V1Mount.read(first)
        return V1Component.model_construct(mount=[first]).get_resolved_mount()[0]
    except Exception as e:
        raise DefinitionError("Invalid mount `{!r}`: {}".format(mounts[0], e)) from e


def _read_plugins(plugins: Any) -> Optional[V1Plugins]:
    if plugins is None or isinstance(plugins, V1Plugins):
        return plugins
    try:
        return V1Plugins.read(plugins)
    except Exception as e:
        raise DefinitionError("Invalid `plugins`: {}".format(e)) from e


def _get_code_root(fields: Dict[str, Any]) -> Optional[str]:
    """The first mount's source: the folder the worker imports from."""
    source = _get_code_mount(fields)
    if not source:
        return None
    # With `build`, the upload goes to the builder, not to this run's pod
    if not fields.get("build"):
        plugins = _read_plugins(fields.get("plugins"))
        for name in ("collect_artifacts", "auto_resume"):
            if getattr(plugins, name, None) is False:
                raise DefinitionError(
                    "`mount` needs `plugins.{}`; without it the upload doesn't "
                    "reach the pod.".format(name)
                )
    if settings.CLIENT_CONFIG.is_managed:
        # In the worker's pod, the mount is the working directory.
        return None
    if not source.path_from or not os.path.isdir(source.path_from):
        raise DefinitionError(
            "The first mount is the code root; `{}` must be a folder.".format(
                source.path_from
            )
        )
    return source.path_from


def _check_target(fn: Callable):
    if inspect.isclass(fn):
        raise DefinitionError(
            "`@op` on a class makes a service, which isn't supported yet."
        )
    if not inspect.isfunction(fn):
        raise DefinitionError("`@op` takes a function, got `{!r}`.".format(fn))
    if "." in fn.__qualname__ or fn.__name__ == "<lambda>":
        raise DefinitionError(
            "`@op` takes a module-level function, got `{}`.".format(fn.__qualname__)
        )
    if inspect.isgeneratorfunction(fn) or inspect.isasyncgenfunction(fn):
        raise DefinitionError("`@op` doesn't support generator functions.")


def _get_signature(fn: Callable) -> inspect.Signature:
    signature = inspect.signature(fn)
    for param in signature.parameters.values():
        if param.kind in _REJECTED_PARAMS:
            raise DefinitionError(
                "`{}`: {} aren't supported.".format(
                    fn.__name__, _REJECTED_PARAMS[param.kind]
                )
            )
    return signature


def _get_worker_container(
    container: Any, image: Optional[str], ref: str, code_mount: Optional[V1Mount]
) -> Any:
    worker = {"command": WORKER_COMMAND, "args": ["--ref", ref]}
    is_dict = container is None or isinstance(container, dict)
    container = dict(container or {}) if is_dict else copy.deepcopy(container)

    def get(key: str) -> Any:
        return container.get(key) if is_dict else getattr(container, key, None)

    if get("command") or get("args"):
        raise DefinitionError(
            "`@op` sets `container.command` and `container.args` itself."
        )
    if image:
        if get("image"):
            raise DefinitionError("Pass `image` or `container.image`, not both.")
        worker["image"] = image
    if code_mount:
        if get("working_dir") or get("workingDir"):
            raise DefinitionError(
                "`@op` sets `container.workingDir` to the first mount."
            )
        # Uploads land under the run's artifacts; a bare mount in its root.
        worker["working_dir"] = ctx_paths.get_run_artifacts_path(
            code_mount.path_to or ""
        )
    for key, value in worker.items():
        if is_dict:
            container[key] = value
        else:
            setattr(container, key, value)
    return container


def _check_fields(fields: Dict[str, Any]):
    owned = sorted(OWNED_FIELDS & {_FIELD_NAMES.get(k, k) for k in fields})
    if owned:
        raise DefinitionError("`@op` sets {} itself.".format(", ".join(owned)))
    unsupported = sorted(UNSUPPORTED_FIELDS & fields.keys())
    if unsupported:
        raise DefinitionError(
            "`@op` doesn't support {} yet.".format(", ".join(unsupported))
        )
    service = sorted(SERVICE_FIELDS & fields.keys())
    if service:
        raise DefinitionError(
            "{} make a service, which `@op` doesn't support yet.".format(
                ", ".join(service)
            )
        )
    for name in ("sandbox", "ssh"):
        if is_plugin_enabled(_get_plugin(fields.get("plugins"), name)):
            raise DefinitionError(
                "`plugins.{}` makes a service, which `@op` doesn't support yet.".format(
                    name
                )
            )


def _get_concurrency(concurrency: Any) -> Optional[int]:
    """`concurrency=`: how many of the op's call's children run at once."""
    if concurrency is not None and (
        isinstance(concurrency, bool)
        or not isinstance(concurrency, int)
        or concurrency < 1
    ):
        raise DefinitionError(
            "`concurrency` takes a positive int, got `{!r}`.".format(concurrency)
        )
    return concurrency


def _build_component(
    fn: Callable, signature: inspect.Signature, ref: str, fields: Dict[str, Any]
) -> V1Component:
    _check_fields(fields)
    fields = dict(fields)
    container = _get_worker_container(
        fields.pop("container", None),
        fields.pop("image", None),
        ref,
        # With `build`, the job runs in the built image, not in the upload
        None if fields.get("build") else _get_code_mount(fields),
    )
    hints = get_hints(fn)
    inputs = [
        get_input(param, hints.get(name, EMPTY))
        for name, param in signature.parameters.items()
    ]
    outputs = get_outputs(hints.get("return", EMPTY))
    for io in outputs:
        # The platform checks a param against the output of the same name too
        if io.name in signature.parameters:
            raise DefinitionError(
                "`{}`: `{}` is the output's name; rename the parameter.".format(
                    fn.__name__, io.name
                )
            )
    if any(io.type == ARTIFACTS for io in outputs):
        plugins = _read_plugins(fields.get("plugins"))
        if getattr(plugins, "collect_artifacts", None) is False:
            raise DefinitionError(
                "`{}` returns an `Artifact`, which needs `plugins.collect_artifacts`; "
                "without it the run doesn't store files.".format(fn.__name__)
            )
    fields.setdefault("name", fn.__name__)
    try:
        return V1Component(
            inputs=inputs, outputs=outputs, container=container, **fields
        )
    except Exception as e:
        raise DefinitionError(
            "Invalid `@op` fields for `{}`: {}".format(fn.__name__, e)
        ) from e


def _log(log: Callable, values: Dict[str, Any]):
    """Logs what a run can store: a local call leaves out values that aren't
    JSON or are over the inline limit."""
    kept = {}
    for name, value in values.items():
        try:
            check_json(value, name)
            check_size(value, name)
        except ValueError:
            continue
        kept[name] = value
    if kept:
        log(async_req=False, **kept)


def _check_arguments_size(values: Dict[str, Any]):
    # Stored together, in the run's params and inputs
    try:
        check_size(values, "arguments")
    except ValueError as e:
        raise ArgumentError(str(e)) from e


class Op:
    """A function with the component that runs it remotely."""

    def __init__(self, fn: Callable, fields: Dict[str, Any]):
        _check_target(fn)
        # `symlinkMode` and `symlink_mode` both reach the model; read one spelling
        fields = {_FIELD_NAMES.get(k, k): v for k, v in fields.items()}
        # Not a component field: it limits the children of the op's call
        self._concurrency = _get_concurrency(fields.pop("concurrency", None))
        fields = _expand_upload(fields)
        self._fn = fn
        self._signature = _get_signature(fn)
        self._ref = get_ref(fn, _get_code_root(fields), fields.get("symlink_mode"))
        self._component = _build_component(fn, self._signature, self._ref, fields)
        self._inputs = {io.name: io for io in self._component.inputs}
        hints = get_hints(fn)
        self._artifact_lists = {
            name for name, hint in hints.items() if is_artifact_list(hint)
        }
        # Its fields are the outputs: callers get it back
        returns = hints.get("return", EMPTY)
        self._result_class = returns if get_fields(returns) else None
        functools.update_wrapper(self, fn)

    @property
    def fn(self) -> Callable:
        return self._fn

    @property
    def ref(self) -> str:
        return self._ref

    @property
    def component(self) -> V1Component:
        return self._component.model_copy(deep=True)

    @property
    def concurrency(self) -> Optional[int]:
        return self._concurrency

    @property
    def aio(self) -> Aio:
        """The remote calls to use in async code: they don't block its event loop."""
        return Aio(self)

    def __call__(self, *args, **kwargs):
        if inspect.iscoroutinefunction(self._fn):
            return self._call_async(args, kwargs)
        with self._local_run(args, kwargs) as outputs:
            value = self._fn(*args, **kwargs)
            outputs.update(self._get_outputs(value))
            return value

    async def _call_async(self, args, kwargs):
        if not is_recorded():
            return await self._fn(*args, **kwargs)
        async with in_threads(self._local_run(args, kwargs)) as outputs:
            value = await self._fn(*args, **kwargs)
            outputs.update(self._get_outputs(value))
            return value

    def _get_outputs(self, value: Any) -> Dict[str, Any]:
        """The outputs of a local call's run: each field of the returned class,
        or `result`."""
        if self._result_class is None:
            return {RESULT: value}
        names = [io.name for io in self._component.outputs]
        return {name: getattr(value, name) for name in names if hasattr(value, name)}

    @contextmanager
    def _local_run(self, args, kwargs) -> Iterator[Dict[str, Any]]:
        """A local call's run, until the call returns. Yields the outputs to log."""
        outputs = {}
        with local_call(self._component, self._concurrency) as run:
            if run:
                _log(run.log_inputs, self._arguments(args, kwargs))
            yield outputs
            if run:
                _log(run.log_outputs, outputs)

    def _arguments(self, args, kwargs) -> Dict[str, Any]:
        try:
            bound = self._signature.bind(*args, **kwargs)
        except TypeError:
            # The function's own call raises it
            return {}
        bound.apply_defaults()
        return bound.arguments

    def bind(self, *args, **kwargs) -> Operation:
        """Validates the function's arguments; returns an `Operation`, no submission.

        An `Invocation` argument, or one of its `outputs`, passes that run's value
        with a data edge: `bind` waits for it and raises unless it succeeded.
        """
        arguments = self._get_arguments(args, kwargs)
        for name, value in arguments.items():
            if isinstance(value, AsyncInvocation):
                raise ArgumentError(
                    "`{}` is an `AsyncInvocation`: call `.aio.remote()` or "
                    "`.aio.submit()` instead.".format(name),
                    param=name,
                )
        # Only `dag` edges gate scheduling: a ref to an unfinished run would compile
        # against missing outputs.
        results = {
            name: self._validate(name, value._invocation._result(None, value.name))
            for name, value in arguments.items()
            if isinstance(value, Output)
        }
        return self._get_operation(arguments, results)

    def _get_arguments(self, args, kwargs) -> Dict[str, Any]:
        """The call's arguments, validated. An invocation passes its `result`
        output; outputs are left as they are: their values aren't known yet."""
        try:
            bound = self._signature.bind(*args, **kwargs)
        except TypeError as e:
            raise ArgumentError("`{}`: {}".format(self._fn.__name__, e)) from e
        bound.apply_defaults()
        arguments = {}
        for name, value in bound.arguments.items():
            if isinstance(value, Invocation):
                value = value._output_for(name)
            elif not isinstance(value, (AsyncInvocation, Output)):
                value = self._validate(name, value)
            arguments[name] = value
        return arguments

    def _validate(self, name: str, value: Any) -> Any:
        default = self._signature.parameters[name].default
        if value is None and default not in (EMPTY, None):
            raise ArgumentError(
                "`{}`: the platform replaces `None` with the default `{!r}`.".format(
                    name, default
                ),
                param=name,
            )
        if isinstance(value, Artifact):
            value = self._get_stored(name, value)
        io = self._inputs[name]
        try:
            if name in self._artifact_lists and isinstance(value, (list, tuple)):
                value = self._merge_stored(name, value)
            # An artifact's value stays the dict that params store
            value = io.validate_value(value, parse=io.type != ARTIFACTS)
            check_json(value, name)
        except Exception as e:
            raise ArgumentError(str(e), param=name) from e
        return value

    def _get_stored(self, name: str, artifact: Artifact) -> Dict[str, List[str]]:
        if self._inputs[name].type != ARTIFACTS:
            raise ArgumentError(
                "`{}`: annotate the parameter with `Artifact` to pass one.".format(
                    name
                ),
                param=name,
            )
        if not artifact._stored:
            raise ArgumentError(
                "`{}`: no run stored `{}`. Return it from a remote function, or "
                "upload it with `mount`.".format(name, artifact.path),
                param=name,
            )
        return artifact._stored

    def _merge_stored(self, name: str, values: Sequence) -> Dict[str, List[str]]:
        """The artifacts of a list, as one value: files first, then folders."""
        files, dirs = [], []
        for value in values:
            if isinstance(value, Artifact):
                value = self._get_stored(name, value)
            value = self._inputs[name].validate_value(value, parse=False)
            files += value.get("files") or []
            dirs += value.get("dirs") or []
        if not files and not dirs:
            # An empty value makes the init container download the whole store
            raise ArgumentError("`{}`: pass at least one artifact.".format(name))
        return {k: v for k, v in (("files", files), ("dirs", dirs)) if v}

    def _get_operation(
        self, arguments: Dict[str, Any], results: Dict[str, Any]
    ) -> Operation:
        """`results` has the validated value of each argument that's an output."""
        _check_arguments_size({**arguments, **results})
        params = {}
        for name, value in arguments.items():
            if name in results:
                # The server fills it from the run's output and links the runs
                params[name] = {
                    "ref": "runs.{}".format(value.uuid),
                    "value": "outputs.{}".format(value.name),
                    "verbatim": True,
                }
            else:
                params[name] = {"value": value, "verbatim": True}
        return Operation(
            component=self._component, params=params, result_class=self._result_class
        )

    def remote(self, *args, **kwargs) -> Any:
        """Runs remotely and returns the value: `op.bind(*args, **kwargs).remote()`."""
        return self.bind(*args, **kwargs).remote()

    def submit(self, *args, **kwargs) -> Invocation:
        """Submits without waiting: `op.bind(*args, **kwargs).submit()`."""
        return self.bind(*args, **kwargs).submit()

    def map(
        self, *iterables, concurrency: int = 8, return_exceptions: bool = False
    ) -> List[Any]:
        """Runs the function remotely once per item, as one run, and returns the
        values in input order.

        Each iterable gives one positional argument, paired by position. A failed
        run raises `MapError` once all of them ended, or with
        `return_exceptions=True`, its exception takes its item's place.
        """
        if (
            isinstance(concurrency, bool)
            or not isinstance(concurrency, int)
            or concurrency < 1
        ):
            raise ArgumentError(
                "`concurrency` takes a positive int, got `{!r}`.".format(concurrency)
            )
        values = []
        for args in get_items(iterables):
            if any(
                isinstance(arg, (Invocation, AsyncInvocation, Output)) for arg in args
            ):
                raise ArgumentError(
                    "`map` takes values: pass the invocation's `result()`, not the "
                    "invocation."
                )
            arguments = self._get_arguments(args, {})
            _check_arguments_size(arguments)
            # Its own copy: the caller can reuse the object for the next item
            values.append(copy.deepcopy(arguments))
        if not values:
            return []
        mapping = V1Mapping(values=values, concurrency=concurrency, verbatim=True)
        invocation = Operation(component=self._component, matrix=mapping).submit()
        return get_results(
            invocation.client,
            self._component,
            len(values),
            return_exceptions,
            self._result_class,
        )

    def attach(self, run_uuid: str) -> Invocation:
        """The `Invocation` of a run already submitted; never resubmits."""
        return Invocation(
            get_client(run_uuid=run_uuid), self._component, self._result_class
        )

    def __repr__(self):
        return "<Op {}>".format(self._ref)
