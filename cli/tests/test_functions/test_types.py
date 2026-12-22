from dataclasses import dataclass
from datetime import date, datetime
import inspect
import pytest
import sys
from typing import (
    Annotated,
    Any,
    ClassVar,
    Dict,
    List,
    Literal,
    NamedTuple,
    Optional,
    Tuple,
    TypedDict,
    Union,
)

from pydantic import BaseModel, ConfigDict

from polyaxon._functions.artifact import Artifact
from polyaxon._functions.exceptions import DefinitionError
from polyaxon._functions.types import (
    DEPTH_LIMIT,
    EMPTY,
    check_json,
    get_fields,
    get_input,
    get_output,
    get_outputs,
    resolve_annotation,
)
from polyaxon._utils.test_utils import BaseTestCase


class Scores(NamedTuple):
    loss: float
    model: Artifact


@dataclass
class ScoresData:
    loss: float
    model: Artifact
    version: ClassVar[int] = 1
    _cache: Optional[dict] = None


class ScoresModel(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    loss: float
    model: Artifact


class Plain:
    loss: float


class Counts(TypedDict):
    count: int


class Nested(NamedTuple):
    scores: Scores


class Models(NamedTuple):
    models: List[Artifact]


def _param(name, default=EMPTY):
    return inspect.Parameter(
        name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default
    )


@pytest.mark.functions_mark
class TestResolveAnnotation(BaseTestCase):
    def test_supported_annotations(self):
        cases = [
            (EMPTY, ("any", False, None)),
            (Any, ("any", False, None)),
            (str, ("str", False, None)),
            (int, ("int", False, None)),
            (float, ("float", False, None)),
            (bool, ("bool", False, None)),
            (dict, ("dict", False, None)),
            (Dict[str, int], ("dict", False, None)),
            (list, ("list", False, None)),
            (List[int], ("list", False, None)),
            (Tuple[int, ...], ("list", False, None)),
            (Optional[int], ("int", True, None)),
            (Union[int, str], ("any", False, None)),
            (Optional[Union[int, str]], ("any", True, None)),
            (Literal["a", "b"], ("str", False, ["a", "b"])),
            (Optional[Literal[1, 2]], ("int", True, [1, 2])),
            (Artifact, ("artifacts", False, None)),
            (Optional[Artifact], ("artifacts", True, None)),
            (List[Artifact], ("artifacts", False, None)),
            (Optional[List[Artifact]], ("artifacts", True, None)),
        ]
        for hint, expected in cases:
            assert resolve_annotation("x", hint) == expected, hint

    @pytest.mark.skipif(sys.version_info < (3, 10), reason="`X | None` needs 3.10")
    def test_pipe_union(self):
        assert resolve_annotation("x", eval("int | None")) == ("int", True, None)

    def test_rejected_annotations(self):
        for hint, message in [
            (datetime, "isn't supported yet"),
            (date, "isn't supported yet"),
            (bytes, "isn't supported yet"),
            (Annotated[int, "meta"], "isn't supported yet"),
            (Annotated[int, {"description": "count"}], "isn't supported yet"),
            (List[datetime], "isn't supported yet"),
            (Union[int, bytes], "isn't supported yet"),
            (List[List[Artifact]], "inside another type"),
            (List[Optional[Artifact]], "inside another type"),
            (Tuple[Artifact, ...], "inside another type"),
            (Dict[str, Optional[Artifact]], "inside another type"),
            (Union[int, Artifact], "inside another type"),
            (Dict[int, str], "dict keys must be `str`"),
            (Literal["a", 1], "Literal"),
            (set, "unsupported annotation"),
            (object, "unsupported annotation"),
        ]:
            with pytest.raises(DefinitionError, match=message):
                resolve_annotation("x", hint)


@pytest.mark.functions_mark
class TestCheckJson(BaseTestCase):
    def test_portable_values(self):
        for value in [None, "003", 1, 1.5, True, [1, (2, 3)], {"a": [None, {"b": 1}]}]:
            check_json(value, "x")

    def test_non_portable_values(self):
        for value, message in [
            (float("nan"), "isn't valid JSON"),
            (float("inf"), "isn't valid JSON"),
            ({1: "a"}, "isn't a string"),
            ({"a": [object()]}, r"x\['a'\]\[0\]"),
            ({1, 2}, "isn't JSON-portable"),
            (b"x", "isn't JSON-portable"),
        ]:
            with pytest.raises(ValueError, match=message):
                check_json(value, "x")

    def test_depth_limit(self):
        at_limit = 1
        for _ in range(DEPTH_LIMIT):
            at_limit = {"a": at_limit}
        check_json(at_limit, "x")
        cyclic = []
        cyclic.append(cyclic)
        for value in ([at_limit], cyclic):
            with pytest.raises(ValueError, match="^`x`: cyclic, or nested over"):
                check_json(value, "x")


@pytest.mark.functions_mark
class TestInputsOutputs(BaseTestCase):
    def test_required_input(self):
        io = get_input(_param("lr"), float)
        assert io.to_dict() == {"name": "lr", "type": "float"}

    def test_input_with_default(self):
        io = get_input(_param("epochs", 3), int)
        assert io.to_dict() == {
            "name": "epochs",
            "type": "int",
            "value": 3,
            "isOptional": True,
            "verbatim": True,
        }

    def test_optional_input_without_default(self):
        io = get_input(_param("tag"), Optional[str])
        assert io.is_optional is True
        assert io.validate_value(None) is None

    def test_any_input_accepts_none(self):
        for hint in (EMPTY, Any):
            io = get_input(_param("x"), hint)
            assert io.is_optional is True
            assert io.validate_value(None) is None
        assert not get_input(_param("x"), Union[int, str]).is_optional

    def test_literal_input_validates_options(self):
        io = get_input(_param("mode"), Literal["a", "b"])
        assert io.validation.options == ["a", "b"]
        assert io.validate_value("a") == "a"
        with pytest.raises(Exception):
            io.validate_value("c")

    def test_invalid_inputs(self):
        with pytest.raises(DefinitionError, match="Invalid default"):
            get_input(_param("x", object()), Any)
        with pytest.raises(DefinitionError, match="Invalid input/output `x`"):
            get_input(_param("x", "abc"), int)
        with pytest.raises(DefinitionError, match="Invalid input/output `globals`"):
            get_input(_param("globals"), str)
        with pytest.raises(DefinitionError, match="Invalid default"):
            get_input(_param("model", Artifact("model.pt")), Artifact)

    def test_artifact_list_output(self):
        for hint in (List[Artifact], Optional[List[Artifact]]):
            with pytest.raises(DefinitionError, match=r"Returning a `List\[Artifact"):
                get_output(hint)

    def test_artifact_input(self):
        io = get_input(_param("model"), Artifact)
        assert io.to_dict() == {"name": "model", "type": "artifacts", "toInit": True}
        io = get_input(_param("model", None), Artifact)
        assert (io.to_init, io.is_optional, io.value) == (True, True, None)

    def test_outputs(self):
        for hint in (EMPTY, None, type(None)):
            assert get_output(hint).to_dict() == {
                "name": "result",
                "type": "any",
                "isOptional": True,
            }
        for hint, io_type in [(Dict[str, float], "dict"), (Artifact, "artifacts")]:
            assert get_output(hint).to_dict() == {
                "name": "result",
                "type": io_type,
                "isOptional": True,
            }

    def test_one_output_per_field_of_a_returned_class(self):
        # Class variables and private attributes aren't fields
        for hint in (Scores, ScoresData, ScoresModel):
            assert [io.to_dict() for io in get_outputs(hint)] == [
                {"name": "loss", "type": "float", "isOptional": True},
                {"name": "model", "type": "artifacts", "isOptional": True},
            ], hint
        for hint in (EMPTY, int, Dict[str, int], dict, Artifact, Optional[Scores]):
            assert get_fields(hint) == {}, hint
        for hint in (EMPTY, int, Artifact):
            assert [io.name for io in get_outputs(hint)] == ["result"]

    def test_rejected_returned_classes(self):
        for hint, message in [
            (Plain, "must take its fields as keywords"),
            (Counts, "unsupported annotation"),
            (Nested, "`scores`: unsupported annotation"),
            (Models, r"Returning a `List\[Artifact"),
        ]:
            with pytest.raises(DefinitionError, match=message):
                get_outputs(hint)
