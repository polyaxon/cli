from collections.abc import Mapping
from importlib import util
import os
import re
import sys
from types import ModuleType
from typing import Any, Optional, Tuple

from polyaxon._schemas.base import BaseSchemaModel
from polyaxon.exceptions import PolyaxonfileError


# Split after `.py`, so a Windows drive letter stays in the path.
_PYTHON_REF = re.compile(r"^(?P<path>.+\.py)(?::(?P<name>[A-Za-z_]\w*))?$")


def parse_python_ref(value: Any) -> Optional[Tuple[str, Optional[str]]]:
    """`(path, name)` for `file.py` or `file.py:name`, otherwise None."""
    if not isinstance(value, str):
        return None
    match = _PYTHON_REF.match(value.strip())
    if not match:
        return None
    return match.group("path"), match.group("name")


def read_python_ref(value: str) -> Tuple[Any, str]:
    """Imports `file.py[:name]` as the worker does and returns its definition.

    Returns the definition, a model or a mapping, and the name it was read from:
    an `@op` becomes its component and a bound call its operation.
    """
    # The functions package needs the client, which needs this package.
    from polyaxon._functions.op import Op
    from polyaxon._functions.operation import Operation

    parsed = parse_python_ref(value)
    if not parsed:
        raise PolyaxonfileError(
            "`{}` isn't a Python reference, expected `file.py` or "
            "`file.py:name`.".format(value)
        )
    path, name = parsed
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise PolyaxonfileError("Python file `{}` does not exist.".format(path))
    module = _import_script(path, value)
    if name is None:
        name = _select_entry_point(module, path)
    if not hasattr(module, name):
        raise PolyaxonfileError("`{}` has no `{}`.".format(path, name))
    definition = getattr(module, name)
    if isinstance(definition, Op):
        return definition.component, name
    if isinstance(definition, Operation):
        return definition.operation, name
    if isinstance(definition, (BaseSchemaModel, Mapping)):
        return definition, name
    raise PolyaxonfileError(
        "`{}:{}` is a `{}`; expected an `@op`, a bound operation, a component, "
        "an operation or a mapping.".format(path, name, type(definition).__name__)
    )


def _import_script(path: str, ref: str) -> ModuleType:
    from polyaxon._functions.op import SCRIPT_MODULE
    from polyaxon._functions.operation import worker_import

    spec = util.spec_from_file_location(SCRIPT_MODULE, path)
    if spec is None or spec.loader is None:
        raise PolyaxonfileError("Can't load `{}`.".format(path))
    module = util.module_from_spec(spec)
    folder = os.path.dirname(path)
    # In a pod the worker's own script is `SCRIPT_MODULE`; it and the caller's
    # path are put back once the file is read.
    previous = sys.modules.get(SCRIPT_MODULE)
    modules = set(sys.modules)
    sys_path = list(sys.path)
    sys.path.insert(0, folder)
    sys.modules[SCRIPT_MODULE] = module
    try:
        # `.remote()` at the top level raises instead of submitting runs.
        with worker_import(ref):
            spec.loader.exec_module(module)
    except Exception as e:
        raise PolyaxonfileError("Could not import `{}`: {}".format(path, e)) from e
    finally:
        sys.path[:] = sys_path
        _forget_modules(set(sys.modules) - modules, folder)
        if previous is None:
            sys.modules.pop(SCRIPT_MODULE, None)
        else:
            sys.modules[SCRIPT_MODULE] = previous
    return module


def _forget_modules(names, folder: str):
    """Drops the modules imported from `folder`, so another file's same-named
    sibling (`a/settings.py`, `b/settings.py`) isn't served from the cache."""
    folder = os.path.join(os.path.realpath(folder), "")
    for name in names:
        path = getattr(sys.modules.get(name), "__file__", None)
        if path and os.path.realpath(path).startswith(folder):
            sys.modules.pop(name, None)


def _select_entry_point(module: ModuleType, path: str) -> str:
    from polyaxon._functions.op import SCRIPT_MODULE, Op

    if hasattr(module, "main"):
        return "main"
    # Ops the file defines, not those it imports; an alias counts once.
    ops = {}
    for attr, value in vars(module).items():
        if isinstance(value, Op) and value.fn.__module__ == SCRIPT_MODULE:
            ops.setdefault(id(value), attr)
    if len(ops) == 1:
        return next(iter(ops.values()))
    if ops:
        raise PolyaxonfileError(
            "`{}` defines several ops: {}; pass `{}:name`.".format(
                path, ", ".join(sorted(ops.values())), path
            )
        )
    raise PolyaxonfileError(
        "`{}` has no entry point: define `main` or an `@op`.".format(path)
    )
