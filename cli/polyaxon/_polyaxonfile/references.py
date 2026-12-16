from collections.abc import Mapping
import os
from typing import Optional, Tuple, Union

from polyaxon._config.spec import ConfigSpec
from polyaxon._flow.operations.operation import V1Operation
from polyaxon._flow.polyaxonfile import V1Polyaxonfile
from polyaxon._flow.run.dag import V1Dag, V1DagShortcut
from polyaxon._flow.run.enums import V1RunKind
from polyaxon._flow.run.patch import validate_run_patch
from polyaxon._polyaxonfile.python import parse_python_ref, read_python_ref
from polyaxon._polyaxonfile.specs import read_polyaxonfile
from polyaxon.exceptions import PolyaxonfileError, PolyaxonSchemaError


def collect_dag_components(
    dag: Union[V1Dag, V1DagShortcut, Mapping],
    path_context: Optional[str] = None,
    sources=(),
):
    """Collect references in typed DAGs and partial runtime overlays."""
    if path_context and not sources:
        sources = (("pathRef", os.path.realpath(path_context)),)
    is_mapping = isinstance(dag, Mapping)
    for field in ("components", "operations"):
        entries = dag.get(field) if is_mapping else getattr(dag, field)
        if not isinstance(entries, list):
            continue
        for index, op in enumerate(entries):
            if isinstance(op, Mapping):
                op = read_polyaxonfile(op)
            elif not isinstance(op, V1Polyaxonfile):
                # Leave malformed entries to runtime validation.
                continue
            try:
                _collect_shared_references(op, path_context, sources)
            except Exception as e:
                raise PolyaxonSchemaError(
                    "Pipeline op with name `{}` requires a component with ref `{}`, "
                    "the reference could not be resolved. Error: {}".format(
                        op.name, op.hub_ref or op.url_ref or op.path_ref, e
                    )
                ) from e
            # Mappings stay plain data until composition knows their runtime.
            entries[index] = op.to_dict(exclude_none=False) if is_mapping else op


def collect_references(
    config: Union[V1Operation, V1Polyaxonfile],
    path_context: Optional[str] = None,
    origin: Optional[Tuple[str, str]] = None,
):
    """`origin` is the reference the config was read from, `(kind, value)`;
    it defaults to the `path_context` file."""
    if origin is None and path_context:
        origin = ("pathRef", os.path.realpath(path_context))
    sources = (origin,) if origin else ()
    return _collect_shared_references(config, path_context, sources)


def _collect_shared_references(config, path_context, sources):
    if config.component is not None:
        _collect_shared_references(config.component, path_context, sources)
    else:
        reference = None
        source_path = path_context
        if config.hub_ref:
            reference = ("hubRef", config.hub_ref)
            source = ConfigSpec.get_from(config.hub_ref, "hub")
        elif config.url_ref:
            reference = ("urlRef", config.url_ref)
            source = ConfigSpec.get_from(config.url_ref, "url")
        elif config.path_ref:
            python_ref = parse_python_ref(config.path_ref)
            remote = next(
                (ref for ref in sources if ref[0] in ("hubRef", "urlRef")), None
            )
            if python_ref and remote:
                # A remote file must not make the client import local code.
                raise PolyaxonfileError(
                    "A Python pathRef `{}` can't be resolved from {} `{}`.".format(
                        config.path_ref, *remote
                    )
                )
            source_path = python_ref[0] if python_ref else config.path_ref
            if path_context:
                source_path = os.path.join(
                    os.path.dirname(os.path.abspath(path_context)), source_path
                )
            source_path = os.path.abspath(source_path)
            reference = ("pathRef", os.path.realpath(source_path))
            if not os.path.isfile(source_path):
                raise PolyaxonfileError(
                    "Path ref `{}` does not exist or is not a file.".format(source_path)
                )
            if python_ref:
                name = python_ref[1]
                source, name = read_python_ref(
                    "{}:{}".format(source_path, name) if name else source_path
                )
                reference = ("pathRef", "{}:{}".format(reference[1], name))
            else:
                source = ConfigSpec.get_from(source_path)

        if reference:
            if reference in sources:
                chain = " -> ".join(
                    "{} `{}`".format(*ref) for ref in (*sources, reference)
                )
                raise PolyaxonfileError(
                    "Polyaxonfile reference cycle: {}".format(chain)
                )
            try:
                component = read_polyaxonfile(source)
                _collect_shared_references(
                    component, source_path, (*sources, reference)
                )
            except Exception as e:
                raise PolyaxonfileError(
                    "Could not resolve {} `{}`: {}".format(*reference, e)
                ) from e
            config.component = component

    if isinstance(config.run, Mapping) and config.component is not None:
        native_run = config.component.get_native_run()
        if native_run is not None and native_run.kind == V1RunKind.DAG:
            # Parse local DAG entries so their file references can be collected.
            config.run = validate_run_patch(config.run, native_run.kind)

    if config.is_dag_run or isinstance(config.run, Mapping):
        collect_dag_components(config.run, path_context, sources)
    if config.dag is not None:
        collect_dag_components(config.dag, path_context, sources)
    return config
