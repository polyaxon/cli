from typing import Dict, List, Optional
from typing_extensions import Literal

from clipped.compact.pydantic import field_validator, validation_after
from clipped.config.schema import skip_partial_after
from clipped.utils.bools import to_bool
from polyaxon._flow.io import V1IO
from polyaxon._flow.operations.base import BaseOp
from polyaxon._flow.params import ParamSpec, ops_params
from polyaxon._flow.plugins import is_plugin_enabled
from polyaxon._flow.run.container_shortcuts import CONTAINER_SHORTCUT_FIELDS
from polyaxon._flow.run.enums import V1RunKind
from polyaxon._flow.run.runtime import RunMixin, V1Runtime, iter_shortcut_workloads
from polyaxon.exceptions import PolyaxonSchemaError


class V1CompiledOperation(BaseOp, RunMixin):
    _IDENTIFIER = "compiled_operation"
    _CUSTOM_DUMP_FIELDS = {"run", "termination"}

    kind: Literal["compiled_operation"] = _IDENTIFIER
    inputs: Optional[List[V1IO]] = None
    outputs: Optional[List[V1IO]] = None
    contexts: Optional[List[V1IO]] = None
    run: Optional[V1Runtime] = None

    @field_validator("run", **validation_after)
    @classmethod
    def validate_native_run(cls, run):
        for path, workload in iter_shortcut_workloads(run):
            for field in CONTAINER_SHORTCUT_FIELDS:
                if field in workload.model_fields_set:
                    raise ValueError(
                        f"{path}.{field} is an authoring shortcut and cannot appear "
                        "in a compiled operation."
                    )
        return run

    def get_run_kind(self):
        return self.run.kind if self.run else None

    @skip_partial_after
    def validate_sandbox_kind(self):
        plugins = self.plugins
        # `plugins` can also be a template reference string.
        sandbox = getattr(plugins, "sandbox", None)
        ssh = getattr(plugins, "ssh", None)
        sandbox_enabled = is_plugin_enabled(sandbox)
        ssh_enabled = is_plugin_enabled(ssh)
        if not sandbox_enabled and not ssh_enabled:
            return self

        run = self.run
        if run and run.kind == V1RunKind.SERVICE:
            return self

        got = run.kind if run else "unset"
        if sandbox_enabled:
            raise ValueError(
                "plugins.sandbox is only supported on kind: service in this version. "
                f"Got kind: {got}."
            )
        raise ValueError(
            "plugins.ssh is only supported on kind: service in this version. "
            f"Got kind: {got}."
        )

    def validate_params(
        self,
        params: Optional[Dict] = None,
        context: Optional[Dict] = None,
        is_template: bool = True,
        check_all_refs: bool = False,
        parse_values: bool = False,
        parse_joins: bool = True,
    ) -> List[ParamSpec]:
        return ops_params.validate_params(
            inputs=self.inputs,
            outputs=self.outputs,
            contexts=self.contexts,
            params=params,
            matrix=self.matrix,
            joins=self.joins if parse_joins else None,
            context=context,
            is_template=is_template,
            check_all_refs=check_all_refs,
            parse_values=parse_values,
            strict_params=to_bool(self.strict_params, handle_none=True),
        )

    def apply_params(self, params=None, context=None):
        context = context or {}
        validated_params = self.validate_params(
            params=params,
            context=context,
            is_template=False,
            check_all_refs=True,
            parse_values=True,
        )
        if not validated_params:
            return

        param_specs = {}
        for param in validated_params:
            param_specs[param.name] = param

        processed_params = set([])

        def set_io(io):
            if not io:
                return
            for i in io:
                if i.name in param_specs:
                    processed_params.add(i.name)
                    i.is_optional = True
                    if param_specs[i.name].param.is_literal:
                        current_param = param_specs[i.name].param
                        value = current_param.value
                        if hasattr(value, "to_param"):
                            value = value.to_param()
                        i.value = value
                        # The param decides, over a default's mark
                        i.verbatim = current_param.verbatim
                        if current_param.connection:
                            i.connection = current_param.connection
                        if current_param.to_init:
                            i.to_init = current_param.to_init
                        if current_param.to_env:
                            i.to_env = current_param.to_env

        def set_contexts() -> List[V1IO]:
            context_params = [p for p in param_specs if p not in processed_params]
            contexts = []
            for p in context_params:
                current_param = param_specs[p].param
                contexts.append(
                    V1IO.model_construct(
                        name=p,
                        value=current_param.value,
                        is_optional=True,
                        connection=current_param.connection,
                        to_init=current_param.to_init,
                        to_env=current_param.to_env,
                        verbatim=current_param.verbatim,
                    )
                )

            return contexts

        set_io(self.inputs)
        set_io(self.outputs)
        self.contexts = set_contexts()

    def get_env_io(self) -> List[List]:
        def get_env_io(io: List[V1IO]) -> List[List]:
            return [[i.to_env, i.value] for i in io if i.to_env]

        return (
            get_env_io(self.inputs or [])
            + get_env_io(self.outputs or [])
            + get_env_io(self.contexts or [])
        )

    def get_io_names(self) -> List[str]:
        def get_io_name(io: List[V1IO]) -> List[str]:
            return [i.name for i in io if i.name]

        return (
            get_io_name(self.inputs or [])
            + get_io_name(self.outputs or [])
            + get_io_name(self.contexts or [])
        )

    def apply_image_destination(self, image: str):
        self.run.apply_image_destination(image)

    @property
    def has_pipeline(self):
        return self.is_dag_run or self.matrix or self.schedule

    def validate_build(self):
        if self.build and self.is_dag_run:
            raise PolyaxonSchemaError(
                "Operations with dag runtime do not support the `build` section."
            )

    def get_replica_types(self):
        if self.is_distributed_run:
            return self.run.get_replica_types()
