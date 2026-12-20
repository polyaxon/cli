from typing import Dict, List, Optional, Union
from typing_extensions import Literal

from clipped.compact.pydantic import (
    Field,
    PositiveInt,
    field_validator,
    model_validator,
    validation_after,
)
from clipped.types.ref_or_obj import RefField
from clipped.utils.strings import is_template_ref
from polyaxon._flow.early_stopping import V1EarlyStopping
from polyaxon._flow.matrix.base import BaseSearchConfig
from polyaxon._flow.matrix.enums import V1MatrixKind


class V1Mapping(BaseSearchConfig):
    """Mapping is a flexible way for dynamically executing a component sequentially or in parallel
    based on a list of parameter combinations.

    Args:
        kind: str, should be equal `mapping`
        values: List[Dict]
        concurrency: int, optional
        name_suffix: str, optional
        early_stopping: List[[EarlyStopping](/docs/references/polyaxonfile/helpers/early-stopping)], optional
        verbatim: bool, optional

    ## YAML usage

    ```yaml
    >>> matrix:
    >>>   kind: mapping
    >>>   values:
    >>>   concurrency:
    >>>   nameSuffix:
    >>>   earlyStopping:
    >>>   verbatim:
    ```

    ## Python usage

    ```python
    >>> from polyaxon.schemas import V1Mapping, V1FailureEarlyStopping
    >>> mapping = V1Mapping(
    >>>     values=[{...}, {...}, ...],
    >>>     concurrency=4,
    >>>     early_stopping=[V1FailureEarlyStopping(...)]
    >>> )
    ```

    ## Fields

    ### kind

    The kind signals to the CLI, client, and other tools that this matrix is mapping.

    If you are using the python client to create the mapping,
    this field is not required and is set by default.

    ```yaml
    >>> matrix:
    >>>   kind: mapping
    ```

    ### values

    A List of dictionaries (key/value objects) that will be used to pass
    those dictionaries as params to each execution.

    ```yaml
    >>> matrix:
    >>>   values:
    >>>     - lr: 0.001
    >>>       dropout: 0.1
    >>>     - lr: 0.01
    >>>       dropout: 0.2
    >>>     - lr: 0.1
    >>>       dropout: 0.3
    ```

    ### concurrency

    An optional value to set the number of concurrent operations.

    <blockquote className="light">
    This value only makes sense if less or equal to the total number of possible runs.
    </blockquote>

    ```yaml
    >>> matrix:
    >>>   concurrency: 2
    ```

    For more details about concurrency management,
    please check the [concurrency section](/docs/references/polyaxonfile/helpers/concurrency/).

    ### nameSuffix

    An optional suffix for the names of the runs created by the matrix.
    By default each run gets a short id from its uuid, e.g. `train-a1b2c3d4`.

    ```yaml
    >>> matrix:
    >>>   kind: mapping
    >>>   nameSuffix: "{{ lr }}-{{ batch_size }}"
    ```

    For more details, please check the
    [run names section](/docs/references/polyaxonfile/orchestration/matrix/overview/#run-names).

    ### earlyStopping

    A list of early stopping conditions to check for terminating
    all operations managed by the pipeline.
    If one of the early stopping conditions is met,
    a signal will be sent to terminate all running and pending operations.

    ```yaml
    >>> matrix:
    >>>   earlyStopping: ...
    ```

    For more details please check the
    [early stopping section](/docs/references/polyaxonfile/helpers/early-stopping/).

    ### verbatim

    An optional flag to pass every value as written to its run:
    type-validated, but neither rendered nor evaluated,
    like a [verbatim param](/docs/references/polyaxonfile/specification/params/#verbatim).
    The values must be an explicit list.

    ```yaml
    >>> matrix:
    >>>   kind: mapping
    >>>   verbatim: true
    >>>   values:
    >>>     - id: "007"
    >>>       query: "{{ not a template }}"
    ```
    """

    _IDENTIFIER = V1MatrixKind.MAPPING

    kind: Literal[V1MatrixKind.MAPPING] = _IDENTIFIER
    values: Union[List[Dict], RefField]
    concurrency: Optional[Union[PositiveInt, RefField]] = None
    early_stopping: Optional[Union[List[V1EarlyStopping], RefField]] = Field(
        alias="earlyStopping", default=None
    )
    verbatim: Optional[bool] = None

    @field_validator("concurrency")
    def check_concurrency(cls, v):
        if v and v < 1:
            raise ValueError(
                f"concurrency must be greater than 1, received `{v} instead."
            )
        return v

    @model_validator(**validation_after)
    def check_verbatim(self):
        # A template would render the values this flag keeps as written
        if self.verbatim and not isinstance(self.values, list):
            raise ValueError("A verbatim mapping requires an explicit list of values.")
        return self

    def has_key(self, key: str):
        if is_template_ref(self.values):
            return True
        return self.values and key in set(self.values[0].keys())
