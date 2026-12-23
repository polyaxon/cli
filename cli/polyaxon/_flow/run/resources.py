from typing import ClassVar, Optional, Set, Union

from clipped.compact.pydantic import StrictStr
from clipped.types.numbers import StrictIntOrFloat
from clipped.utils.units import to_cpu_value, to_memory_bytes
from polyaxon._flow.run.container_shortcuts import SHM
from polyaxon._k8s.k8s_schemas import V1Container
from polyaxon._schemas.base import BaseSchemaModel


class V1RunResources(BaseSchemaModel):
    cpu: Optional[Union[StrictIntOrFloat, StrictStr]] = None
    memory: Optional[Union[StrictIntOrFloat, StrictStr]] = None
    gpu: Optional[Union[StrictIntOrFloat, StrictStr]] = None
    custom: Optional[Union[StrictIntOrFloat, StrictStr]] = None
    cost: Optional[Union[StrictIntOrFloat, StrictStr]] = None

    _MEMORY: ClassVar[str] = "memory"
    _CPU: ClassVar[str] = "cpu"
    _GPU: ClassVar[str] = "gpu"
    _CUSTOM_RESOURCE: ClassVar[str] = "custom"
    _COST: ClassVar[str] = "cost"

    _VALUES: ClassVar[Set[str]] = {_MEMORY, _CPU, _GPU, _CUSTOM_RESOURCE, _COST}
    # Sizes, not device counts: they would replace the count in queue quotas.
    _NOT_CUSTOM: ClassVar[Set[str]] = {"ephemeral-storage", SHM}

    @classmethod
    def validate_memory(cls, value):
        return to_memory_bytes(value or 0)

    @classmethod
    def validate_cpu(cls, value):
        return to_cpu_value(value or 0)

    @classmethod
    def validate_resource(cls, value):
        try:
            return float(value or 0)
        except (ValueError, TypeError):
            return 0

    @classmethod
    def from_container(cls, container: V1Container):
        result = cls(memory=0, cpu=0, gpu=0, custom=0, cost=0)
        if not container or not container.resources:
            return result

        resources = container.resources
        if hasattr(resources, "to_dict"):
            resources = resources.to_dict()

        requests = resources.get("requests") or {}
        limits = resources.get("limits") or {}

        for k, v in requests.items():
            if k == cls._MEMORY:
                result.memory = v
            elif k == cls._CPU:
                result.cpu = v
            elif cls._GPU in k:
                result.gpu = v
            elif k not in cls._NOT_CUSTOM:
                result.custom = v
        # We only set limits if no requests is provided
        for k, v in limits.items():
            if k == cls._MEMORY:
                result.memory = result.memory if result.memory else v
            elif k == cls._CPU:
                result.cpu = result.cpu if result.cpu else v
            elif cls._GPU in k:
                result.gpu = result.gpu if result.gpu else v
            elif not result.custom and k not in cls._NOT_CUSTOM:
                result.custom = v

        # Parse values
        result.memory = cls.validate_memory(result.memory)
        result.cpu = cls.validate_cpu(result.cpu)
        result.gpu = cls.validate_resource(result.gpu)
        result.custom = cls.validate_resource(result.custom)
        return result

    def __add__(self, other):
        if not other:
            return self

        def _get_value(v1, v2):
            # Rounded to nano units: 0.1 + 0.2 would not fit a quota of 0.3
            return round((v1 or 0) + (v2 or 0), 9)

        return V1RunResources(
            memory=_get_value(self.memory, other.memory),
            cpu=_get_value(self.cpu, other.cpu),
            gpu=_get_value(self.gpu, other.gpu),
            custom=_get_value(self.custom, other.custom),
            cost=_get_value(self.cost, other.cost),
        )
