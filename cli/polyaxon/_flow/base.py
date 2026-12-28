from typing import Dict, List, Optional, Set, Union

from clipped.compact.pydantic import (
    NAME_REGEX,
    Field,
    StrictStr,
    constr,
    field_validator,
    validation_before,
)
from clipped.types.ref_or_obj import BoolOrRef, FloatOrRef, RefField
from clipped.utils.lists import to_list
from polyaxon._contexts import refs as ctx_refs
from polyaxon._flow.builds import V1Build
from polyaxon._flow.cache import V1Cache
from polyaxon._flow.events import V1EventKind, V1EventTrigger
from polyaxon._flow.hooks import V1Hook
from polyaxon._flow.joins import V1Join
from polyaxon._flow.matrix.matrix import MatrixMixin, V1Matrix
from polyaxon._flow.plugins import V1Plugins
from polyaxon._flow.schedules import ScheduleMixin, V1Schedule
from polyaxon._flow.termination import V1Termination
from polyaxon._flow.trigger_policies import V1TriggerPolicy
from polyaxon._schemas.base import BaseSchemaModel
from polyaxon._schemas.lifecycle import V1Statuses
from polyaxon._schemas.types.mounts import V1Mount
from polyaxon._utils.cli_constants import SYMLINK_MODES


class BaseComponent(BaseSchemaModel):
    version: Optional[float] = None
    kind: Optional[StrictStr] = None
    name: Optional[Union[constr(pattern=NAME_REGEX), RefField]] = None
    description: Optional[StrictStr] = None
    tags: Optional[List[StrictStr]] = None
    presets: Optional[List[StrictStr]] = None
    strict_params: Optional[bool] = Field(alias="strictParams", default=None)
    queue: Optional[StrictStr] = None
    namespace: Optional[StrictStr] = None
    cache: Optional[Union[V1Cache, RefField]] = None
    termination: Optional[Union[V1Termination, RefField]] = None
    plugins: Optional[Union[V1Plugins, RefField]] = None
    build: Optional[Union[V1Build, RefField]] = None
    hooks: Optional[Union[List[V1Hook], RefField]] = None
    is_approved: Optional[BoolOrRef] = Field(alias="isApproved", default=None)
    cost: Optional[FloatOrRef] = None
    mount: Optional[List[Union[StrictStr, V1Mount]]] = None
    # How uploads, `polyaxon run -u` and the mounts, treat symlinks
    symlink_mode: Optional[StrictStr] = Field(alias="symlinkMode", default=None)

    @field_validator("tags", "presets", **validation_before)
    def validate_str_list(cls, v):
        if isinstance(v, str):
            return to_list(v, check_str=True)
        return v

    @field_validator("symlink_mode")
    def validate_symlink_mode(cls, v):
        if v is not None and v not in SYMLINK_MODES:
            raise ValueError(
                "`symlinkMode` takes one of {}, got `{}`.".format(
                    ", ".join(SYMLINK_MODES), v
                )
            )
        return v

    def get_resolved_mount(self):
        if not self.mount:
            return []
        resolved_mounts = []
        for mount in self.mount:
            if isinstance(mount, str):
                if ":" in mount:
                    p_from, p_to = mount.split(":", 1)
                else:
                    p_from, p_to = mount, None
                resolved_mounts.append(V1Mount(path_from=p_from, path_to=p_to))
            else:
                resolved_mounts.append(mount)
        return resolved_mounts


class BaseOp(BaseComponent, MatrixMixin, ScheduleMixin):
    _FIELDS_SAME_KIND_PATCH = ["schedule", "matrix", "mount"]

    schedule: Optional[V1Schedule] = None
    events: Optional[Union[List[V1EventTrigger], RefField]] = None
    matrix: Optional[V1Matrix] = None
    joins: Optional[Union[List[V1Join], RefField]] = None
    dependencies: Optional[Union[List[StrictStr], RefField]] = None
    trigger: Optional[Union[V1TriggerPolicy, RefField]] = None
    conditions: Optional[StrictStr] = None
    skip_on_upstream_skip: Optional[bool] = Field(
        alias="skipOnUpstreamSkip", default=None
    )
    allow_failure: Optional[bool] = Field(alias="allowFailure", default=None)

    def get_matrix_kind(self):
        return self.matrix.kind if self.matrix else None

    def get_schedule_kind(self):
        return self.schedule.kind if self.schedule else None

    def get_upstream_statuses_events(self, upstream: Set) -> Dict[str, V1Statuses]:
        statuses_by_refs = {u: [] for u in upstream}
        events = self.events or []  # type: List[V1EventTrigger]
        for e in events:
            entity_ref = ctx_refs.get_entity_ref(e.ref)
            if not entity_ref:
                continue
            if entity_ref not in statuses_by_refs:
                continue
            for kind in e.kinds:
                status = V1EventKind.get_events_statuses_mapping().get(kind)
                if status:
                    statuses_by_refs[entity_ref].append(status)

        return statuses_by_refs

    def has_events_for_upstream(self, upstream: str) -> bool:
        events = self.events or []  # type: List[V1EventTrigger]
        for e in events:
            entity_ref = ctx_refs.get_entity_ref(e.ref)
            if not entity_ref:
                continue
            if entity_ref == upstream:
                return True

        return False
