from typing import List, Optional, Union

from clipped.compact.pydantic import StrictStr, model_validator, validation_after
from clipped.config.patch_strategy import PatchStrategy
from clipped.types.ref_or_obj import BoolOrRef, IntOrRef, RefField

from polyaxon._flow.cache.enums import CacheSection
from polyaxon._schemas.base import BaseSchemaModel


class V1Cache(BaseSchemaModel):
    """Polyaxon provides a caching layer for operation executions,
    it's disabled by default: a run reuses earlier results only when its `cache`
    section sets `enable: true`. The `cache` section of a DAG, a hyperparameter tuning
    or a mapping passes down to its runs, so one section enables caching for all of them.

    When runs are cached their outputs will be reused for future
    runs with similar inputs and component version.

    Args:
        enable: bool, optional
        disable: bool, optional (**Deprecated**: please see enable)
        ttl: int, optional
        io: List[str], optional
        sections: List[str], optional

    ## YAML usage

    ```yaml
    >>> cache:
    >>>   enable:
    >>>   ttl:
    >>>   io:
    >>>   sections:
    ```

    ## Python usage

    ```python
    >>> from polyaxon.schemas import V1Cache
    >>> cache = V1Cache(
    >>>   enable=True,
    >>>   ttl=3600,
    >>>   io=['param1', 'param4'],
    >>>   sections=['init']
    >>> )
    ```

    ## Fields

    ### enable

    Caching is disabled by default. To reuse the results of earlier runs
    with similar inputs and component version, set this field to `true`:

    ```yaml
    >>> cache:
    >>>   enable: true
    ```

    ### disable

    > **Deprecated**: Please use `enable` instead.

    `disable: false` is the same as `enable: true`.
    A `cache` section can set only one of the two fields.

    ### ttl

    When enabled, the cache reuses a run's results every time a new operation
    with similar characteristics is scheduled to run.

    In order to invalidate the cache after a certain period of time you can
    define a time to live value.

    ```yaml
    >>> cache:
    >>>   enable: true
    >>>   ttl: 36000  # 10 hours
    ```

    ### io

    You may want to discard an input/output from being considered for
    the cache state calculation,
    or you may want to cache a component's run irrespective of the params you pass to some io.

    This field gives you full control to define how you want to calculate the cache state.

    ```yaml
    >>> cache:
    >>>   enable: true
    >>>   io: ['param1', 'param4']
    ```

    ### sections

    By default the cache manager will consider the state of the `init`, `connections`,
    and `containers` (command and args) to trigger the cache hit logic.
    You may want to discard a section from being considered for
    the cache state calculation.

    This field gives you allows to define the sections that should be used
    to calculate the cache state.

    ```yaml
    >>> cache:
    >>>   enable: true
    >>>   sections: ['containers']
    ```
    """

    _IDENTIFIER = "cache"

    enable: Optional[BoolOrRef] = None
    disable: Optional[BoolOrRef] = None
    ttl: Optional[IntOrRef] = None
    io: Optional[Union[List[StrictStr], RefField]] = None
    sections: Optional[Union[List[CacheSection], RefField]] = None

    @model_validator(**validation_after)
    def check_enable(self):
        if self.enable is not None and self.disable is not None:
            raise ValueError(
                "Use `enable` or `disable`, not both; `disable` is deprecated."
            )
        return self

    @property
    def is_enabled(self) -> bool:
        return self.enable is True or self.disable is False

    def patch(self, values, strategy=None):
        # A base and a patch that use different switches: only the winner's stays
        if isinstance(values, V1Cache) and (
            (self.enable is not None and values.disable is not None)
            or (self.disable is not None and values.enable is not None)
        ):
            switch = {"enable", "disable"}
            if strategy in (PatchStrategy.PRE_MERGE, PatchStrategy.ISNULL):
                fields = type(self).model_fields.keys() - switch
                return self.patch_obj(self, values, strategy, fields=fields)

            self.enable = self.disable = None
            self.model_fields_set.difference_update(switch)

        return super().patch(values, strategy)
