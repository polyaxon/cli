import asyncio
import importlib
import importlib.util
import inspect
import json
import os
import shutil
import sys
from typing import Any, Callable, Dict, List, Optional, Union

from polyaxon import settings
from polyaxon._client.run import RunClient
from polyaxon._constants.metadata import META_CONCURRENCY
from polyaxon._contexts import paths as ctx_paths
from polyaxon._env_vars.getters.run import get_run_info
from polyaxon._flow.io.io import V1IO
from polyaxon._functions.artifact import Artifact
from polyaxon._functions.exceptions import ArgumentError, SerializationError
from polyaxon._functions.op import SCRIPT_MODULE, Op
from polyaxon._functions.operation import worker_import
from polyaxon._functions.types import (
    EMPTY,
    RESULT,
    check_json,
    check_size,
    get_fields,
    get_hints,
    is_artifact_list,
    resolve_annotation,
)
from polyaxon.exceptions import (
    ApiException,
    PolyaxonContainerException,
    PolyaxonSchemaError,
    PolyaxonValidationError,
)
from polyaxon.types import ARTIFACTS
from traceml import tracking
from traceml.artifacts import V1ArtifactKind
from traceml.tracking.run import Run


AUTH_ERROR = (
    "The worker needs the run's auth context to read its inputs; remove "
    "`plugins.auth: false`."
)


TERMINATION_LOG = "/dev/termination-log"
TERMINATION_LIMIT = 1024


def write_termination_message(error: BaseException):
    """Best effort: Kubernetes copies this file into the container's terminated
    state, and the operator appends it to the run's failure status."""
    if not os.path.exists(TERMINATION_LOG):
        return
    message = "{}: {}".format(type(error).__name__, error)
    try:
        with open(TERMINATION_LOG, "w") as f:
            f.write(message[:TERMINATION_LIMIT])
    except OSError:
        pass


def _add_to_path(path: str):
    # First even when present: an image's `PYTHONPATH=/app:.` puts the working
    # directory behind an older copy of the package in `/app`.
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)


def load_callable(ref: str) -> Callable:
    """Imports `module:qualname` or `path/to/script.py:qualname` from the cwd."""
    module_ref, _, qualname = ref.rpartition(":")
    if not module_ref or not qualname:
        raise PolyaxonContainerException(
            "Invalid ref `{}`, expected `module:function`.".format(ref)
        )
    if module_ref.endswith(".py"):
        path = os.path.abspath(module_ref)
        _add_to_path(os.path.dirname(path))
        spec = importlib.util.spec_from_file_location(SCRIPT_MODULE, path)
        if spec is None or spec.loader is None:
            raise PolyaxonContainerException("Can't load `{}`.".format(path))
        module = importlib.util.module_from_spec(spec)
        sys.modules[SCRIPT_MODULE] = module
        spec.loader.exec_module(module)
    else:
        _add_to_path(os.getcwd())
        module = importlib.import_module(module_ref)

    target = getattr(module, qualname, None)
    if not callable(target):
        raise PolyaxonContainerException(
            "`{}` isn't a function in `{}`.".format(qualname, module_ref)
        )
    return target


# The keys the check reads: an older image rejects keys a newer platform adds
_OUTPUT_IO_KEYS = ("name", "type", "isOptional", "isList", "validation")


def get_output_ios(client: RunClient) -> Dict[str, Optional[V1IO]]:
    """The run's declared outputs, from its compiled content.

    Consumers read the submitted declaration, not the image's copy of the
    function. A declaration the image can't read isn't checked: `None`.
    """
    try:
        ios = json.loads(client.run_data.content or "{}").get("outputs") or []
    except (ValueError, TypeError, AttributeError):
        return {}
    outputs = {}
    for io in ios:
        try:
            output = V1IO.read({k: io[k] for k in _OUTPUT_IO_KEYS if k in io})
        except (ValueError, TypeError, PolyaxonSchemaError):
            output = None
        outputs[io["name"]] = output
    return outputs


def encode_result(value: Any, output: Optional[V1IO] = None, name: str = RESULT) -> Any:
    try:
        check_json(value, name)
        check_size(value, name)
    except ValueError as e:
        raise SerializationError(str(e)) from e
    if output:
        # The IO check a consumer runs, without coercion: a valid value is
        # published as returned
        try:
            output.validate_value(value, parse=False)
        except PolyaxonValidationError:
            expected = "`{}`".format(output.type)
            if output.validation and output.validation.options:
                expected += " in {}".format(output.validation.options)
            # Types only: the value can hold secrets, and the error reaches the
            # run's logs and status
            raise SerializationError(
                "`{}`: expected {}, got `{}`.".format(
                    name, expected, type(value).__name__
                )
            ) from None
    return value


def save_artifact(
    client: Run, artifact: Artifact, output: Optional[V1IO] = None, name: str = RESULT
) -> Dict[str, List[str]]:
    """Stores the file or folder with the run, and returns its path in the store.

    The path includes the run's uuid, so another run can read it as it is.
    """
    if output and output.type != ARTIFACTS:
        raise SerializationError(
            "`{}`: annotate it as an `Artifact` to return one.".format(name)
        )
    if artifact._stored:
        # An argument of the function: another run stored it
        return artifact._stored
    path = os.path.abspath(artifact.path)
    if not os.path.exists(path):
        raise SerializationError(
            "`{}`: `{}` doesn't exist.".format(name, artifact.path)
        )
    basename, is_dir = os.path.basename(path), os.path.isdir(path)
    # The sidecar doesn't enter a linked folder: publish what the link points to
    path = os.path.realpath(path)
    root = os.path.realpath(client.get_artifacts_path())
    # The sidecar uploads the run's folder: what's already there isn't copied
    if os.path.commonpath([root, path]) != root:
        copy = client.get_outputs_path(os.path.join(name, basename))
        # A retry finds the copy of the attempt before it
        if os.path.isdir(copy):
            shutil.rmtree(copy)
        if is_dir:
            shutil.copytree(path, copy)
        else:
            shutil.copy(path, copy)
        path = copy
    rel_path = os.path.relpath(path, root)
    client.log_artifact_ref(
        path=path,
        kind=V1ArtifactKind.DIR if is_dir else V1ArtifactKind.FILE,
        # Lineage is keyed by name: a metric's summary would replace `<field>`
        name=name if name == RESULT else "{}__{}".format(RESULT, name),
        rel_path=rel_path,
    )
    # The run's folder itself is the run's uuid, not `<uuid>/.`
    path = os.path.normpath(os.path.join(client.run_uuid, rel_path))
    return {"dirs" if is_dir else "files": [path]}


def _load_artifact(name: str, key: str, stored: Any) -> Artifact:
    # A CLI or YAML run can set where it lands: `[from, to]`
    path_from, path_to = (
        stored if isinstance(stored, (list, tuple)) else (stored, stored)
    )
    path = os.path.join(ctx_paths.CONTEXT_MOUNT_ARTIFACTS, path_to)
    # A failed download doesn't stop the pod
    if not os.path.exists(path):
        run_uuid, _, rel_path = path_from.partition("/")
        raise ArgumentError(
            "`{}`: run `{}` has no files at `{}`.".format(name, run_uuid, rel_path),
            param=name,
        )
    artifact = Artifact(path)
    artifact._stored = {key: [path_from]}
    return artifact


def load_artifacts(
    name: str, value: Any, is_list: bool
) -> Union[Artifact, List[Artifact]]:
    """The argument's local copies, which an init container downloaded."""
    value = value if isinstance(value, dict) else {}
    paths = [(key, path) for key in ("files", "dirs") for path in value.get(key) or []]
    if not is_list and len(paths) != 1:
        # A CLI or YAML run can pass any `artifacts` value
        raise ArgumentError(
            "`{}` takes one file or folder that a run stored.".format(name), param=name
        )
    artifacts = [_load_artifact(name, key, path) for key, path in paths]
    return artifacts if is_list else artifacts[0]


def get_arguments(client: RunClient) -> Dict[str, Any]:
    """The function's arguments: the run's inputs, read when `client` was created.

    `.remote()` marks its values `verbatim`, so they arrive as sent; a CLI or YAML
    run's values are rendered and typed as for any job.
    """
    return dict(client.run_data.inputs or {})


def run_worker(ref: str):
    """Runs the function with the run's inputs and publishes its result.

    Errors propagate: `fn worker` prints the traceback to the run's logs and
    writes `Type: message` to the termination log, which the run's status shows.
    """
    if settings.CLIENT_CONFIG.no_op or settings.CLIENT_CONFIG.is_offline:
        raise PolyaxonContainerException(
            "The worker can't publish a result in offline or NO_OP mode."
        )
    # From the pod's env: a `.polyaxon/` folder in the image would point
    # `init()` at the run saved there.
    owner, project, run_uuid = get_run_info()
    try:
        # A tracking run collects the pod's resources, and the function's
        # `tracking.log_*` calls log to it without `init`
        client = tracking.init(
            owner=owner, project=project, run_uuid=run_uuid, refresh_data=True
        )
        arguments = get_arguments(client)
    except ApiException as e:
        if e.status in (401, 403):
            raise PolyaxonContainerException(AUTH_ERROR) from e
        raise

    # The sidecar syncs the code folder to the store: no bytecode next to it,
    # here or in processes the function starts (spawn, forkserver)
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    with worker_import(ref):
        fn = load_callable(ref)
    concurrency = fn.concurrency if isinstance(fn, Op) else None
    # Only a root owns children. Set once: a retry keeps a live change
    if (
        concurrency
        and not client.run_data.pipeline
        and META_CONCURRENCY not in (client.run_data.meta_info or {})
    ):
        client.log_meta(async_req=False, **{META_CONCURRENCY: concurrency})
    names = inspect.signature(fn).parameters
    arguments = {k: v for k, v in arguments.items() if k in names}
    hints = get_hints(fn.fn if isinstance(fn, Op) else fn)
    for name, value in arguments.items():
        hint = hints.get(name, EMPTY)
        io_type, _, _ = resolve_annotation(name, hint)
        if io_type == ARTIFACTS and value is not None:
            arguments[name] = load_artifacts(name, value, is_artifact_list(hint))
    outputs = get_output_ios(client)
    value = fn(**arguments)
    if inspect.iscoroutine(value):
        value = asyncio.run(value)
    # The submitted declaration names them; the image's copy only if it can't be read
    fields = get_fields(hints.get("return", EMPTY))
    names = list(outputs) or list(fields) or [RESULT]
    # A class with one `result` field declares what `-> int` does
    is_record = bool(fields) or names != [RESULT]
    values = {RESULT: value}
    if is_record:
        try:
            values = {name: getattr(value, name) for name in names}
        except AttributeError:
            raise SerializationError(
                "Expected fields {}, got `{}`.".format(
                    ", ".join("`{}`".format(name) for name in names),
                    type(value).__name__,
                )
            ) from None
    for name, value in values.items():
        if isinstance(value, Artifact):
            value = save_artifact(client, value, outputs.get(name), name)
        values[name] = encode_result(value, outputs.get(name), name)
    if is_record:
        # Stored together, in the run's outputs (#2207)
        try:
            check_size(values, "outputs")
        except ValueError as e:
            raise SerializationError(str(e)) from e
    client.log_outputs(async_req=False, **values)
