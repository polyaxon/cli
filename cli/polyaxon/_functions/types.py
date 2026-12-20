from datetime import date, datetime
import inspect
import json
import math
import types
from typing import (
    Annotated,
    Any,
    Callable,
    Dict,
    List,
    Literal,
    Optional,
    Tuple,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from polyaxon._flow.io.io import V1IO
from polyaxon._functions.artifact import Artifact
from polyaxon._functions.exceptions import DefinitionError
from polyaxon.types import ARTIFACTS


EMPTY = inspect.Parameter.empty
RESULT = "result"
# Values travel inline, in a run's params, inputs and outputs (#2207)
INLINE_LIMIT = 1024 * 1024
_ENCODER = json.JSONEncoder(separators=(",", ":"))

_SCALARS = {str: "str", int: "int", float: "float", bool: "bool"}
_CONTAINERS = {dict: "dict", list: "list", tuple: "list"}
_UNIONS = (Union, types.UnionType) if hasattr(types, "UnionType") else (Union,)
_NOT_YET = (datetime, date, bytes)


def get_hints(fn: Callable) -> Dict[str, Any]:
    try:
        return get_type_hints(fn, include_extras=True)
    except Exception as e:
        raise DefinitionError(
            "Can't resolve the annotations of `{}`: {}".format(fn.__name__, e)
        ) from e


def is_artifact_list(hint: Any) -> bool:
    """Whether it's `List[Artifact]`, optional or not."""
    if get_origin(hint) in _UNIONS:
        return any(is_artifact_list(arg) for arg in get_args(hint))
    return get_origin(hint) is list and get_args(hint) == (Artifact,)


def _check_nested(name: str, hint: Any):
    if resolve_annotation(name, hint)[0] == ARTIFACTS:
        raise DefinitionError(
            "`{}`: an `Artifact` inside another type than `List` isn't supported "
            "yet.".format(name)
        )


def resolve_annotation(name: str, hint: Any) -> Tuple[str, bool, Optional[List]]:
    """Maps a Python annotation to `(io type, is optional, options)`."""
    origin = get_origin(hint)
    # Before any lookup: `Annotated` metadata can be unhashable.
    if origin is Annotated:
        raise DefinitionError("`{}`: `Annotated` isn't supported yet.".format(name))
    if hint is EMPTY or hint is Any:
        return "any", False, None
    if hint in _SCALARS:
        return _SCALARS[hint], False, None
    if hint in _CONTAINERS:
        return _CONTAINERS[hint], False, None
    if hint is Artifact:
        return ARTIFACTS, False, None
    if hint in _NOT_YET:
        raise DefinitionError(
            "`{}`: `{}` isn't supported yet.".format(name, hint.__name__)
        )

    if is_artifact_list(hint) and origin is list:
        return ARTIFACTS, False, None
    args = get_args(hint)
    if origin in _CONTAINERS:
        if origin is dict and args and args[0] not in (str, Any):
            raise DefinitionError("`{}`: dict keys must be `str`.".format(name))
        for arg in args[1:] if origin is dict else args:
            if arg is not Ellipsis:
                _check_nested(name, arg)
        return _CONTAINERS[origin], False, None
    if origin in _UNIONS:
        members = [arg for arg in args if arg is not type(None)]
        is_optional = len(members) < len(args)
        if len(members) == 1:
            io_type, _, options = resolve_annotation(name, members[0])
            return io_type, is_optional, options
        for member in members:
            _check_nested(name, member)
        return "any", is_optional, None
    if origin is Literal:
        kinds = {type(arg) for arg in args}
        kind = kinds.pop() if len(kinds) == 1 else None
        if kind not in _SCALARS:
            raise DefinitionError(
                "`{}`: `Literal` values must all be one of str, int, float, "
                "bool.".format(name)
            )
        return _SCALARS[kind], False, list(args)

    raise DefinitionError("`{}`: unsupported annotation `{!r}`.".format(name, hint))


def check_json(value: Any, path: str):
    """Raises `ValueError` unless `value` round-trips through JSON unchanged."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("`{}`: {} isn't valid JSON.".format(path, value))
        return
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            check_json(item, "{}[{}]".format(path, i))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("`{}`: key `{!r}` isn't a string.".format(path, key))
            check_json(item, "{}[{!r}]".format(path, key))
        return
    raise ValueError(
        "`{}`: `{}` isn't JSON-portable.".format(path, type(value).__name__)
    )


def check_size(value: Any, path: str):
    """Raises `ValueError` once `value`'s JSON passes `INLINE_LIMIT` bytes.

    Encodes in chunks and stops at the limit, so a huge value fails without
    being encoded whole. Call it after `check_json`.
    """
    size = 0
    for chunk in _ENCODER.iterencode(value):
        size += len(chunk)
        if size > INLINE_LIMIT:
            raise ValueError(
                "`{}`: over the 1 MiB inline limit as JSON; save the data as an "
                "artifact and use its path.".format(path)
            )


def _build_io(**kwargs) -> V1IO:
    try:
        return V1IO(**kwargs)
    except Exception as e:
        raise DefinitionError(
            "Invalid input/output `{}`: {}".format(kwargs["name"], e)
        ) from e


def get_input(param: inspect.Parameter, hint: Any) -> V1IO:
    io_type, is_optional, options = resolve_annotation(param.name, hint)
    kwargs: Dict[str, Any] = {"name": param.name, "type": io_type}
    if io_type == ARTIFACTS:
        # Downloaded before the function starts
        kwargs["to_init"] = True
    if options:
        kwargs["validation"] = {"options": options}
    if param.default is not EMPTY:
        try:
            check_json(param.default, param.name)
        except ValueError as e:
            raise DefinitionError("Invalid default: {}".format(e)) from e
        kwargs["value"] = param.default
        kwargs["is_optional"] = True
        # Passed as written when a CLI or YAML run omits the argument
        kwargs["verbatim"] = True
    elif is_optional or hint is EMPTY or hint is Any:
        # Unannotated and `Any` take any JSON value, `None` included; the platform
        # rejects `None` for a required input. `bind` still rejects an omitted
        # argument. (`Union[int, str]` is also `any`, but excludes `None`.)
        kwargs["is_optional"] = True
    return _build_io(**kwargs)


def get_output(hint: Any) -> V1IO:
    if hint is None or hint is type(None):
        hint = EMPTY
    if is_artifact_list(hint):
        raise DefinitionError("Returning a `List[Artifact]` isn't supported yet.")
    io_type, _, options = resolve_annotation(RESULT, hint)
    kwargs: Dict[str, Any] = {"name": RESULT, "type": io_type, "is_optional": True}
    if options:
        kwargs["validation"] = {"options": options}
    return _build_io(**kwargs)
