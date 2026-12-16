from collections import OrderedDict
from collections.abc import Mapping
import os
from typing import Dict, List, Optional, Union

from clipped.formatting import Printer
from clipped.utils.lists import to_list
from polyaxon._cli.errors import handle_cli_error
from polyaxon._config.spec import ConfigSpec
from polyaxon._flow.init import V1Init
from polyaxon._flow.matrix.matrix import V1Matrix
from polyaxon._polyaxonfile.manager import get_op_specification
from polyaxon._polyaxonfile.params import parse_hparams, parse_params
from polyaxon._polyaxonfile.python import parse_python_ref, read_python_ref
from polyaxon._polyaxonfile.references import (
    collect_references,
)
from polyaxon._polyaxonfile.shortcuts import validate_shortcuts
from polyaxon._polyaxonfile.specs import get_specification
from polyaxon.exceptions import PolyaxonfileError


def _is_file(value) -> bool:
    python_ref = parse_python_ref(value)
    return os.path.isfile(python_ref[0] if python_ref else value)


def check_polyaxonfile(
    polyaxonfile: Optional[str] = None,
    url: Optional[str] = None,
    hub: Optional[str] = None,
    params: Optional[Union[List[str], Dict]] = None,
    hparams: Optional[Union[List[str], Dict]] = None,
    matrix_kind: Optional[str] = None,
    matrix_concurrency: Optional[int] = None,
    matrix_num_runs: Optional[int] = None,
    matrix: Optional[Union[Dict, V1Matrix]] = None,
    presets: Optional[List[str]] = None,
    queue: Optional[str] = None,
    namespace: Optional[str] = None,
    nocache: Optional[bool] = None,
    cache: Optional[Union[int, str, bool]] = None,
    verbose: bool = True,
    is_cli: bool = True,
    to_op: bool = True,
    validate_params: bool = True,
    approved: Optional[Union[int, str, bool]] = None,
    git_init: Optional[V1Init] = None,
    ignore_template: bool = False,
    strict_params: Optional[bool] = None,
    shortcuts: Optional[Dict] = None,
    sandbox: bool = False,
):
    if url and hub:
        message = "You can only use one and only one option: hub or url."
        if is_cli:
            Printer.error(message, sys_exit=True)
        else:
            raise PolyaxonfileError(message)
    # An inline container defines the run, so the default polyaxonfile is not read.
    if not any([polyaxonfile, url, hub]) and "container" not in (shortcuts or {}):
        polyaxonfile = check_default_path(path=".")
    if not any([polyaxonfile, url, hub, shortcuts, sandbox]):
        message = (
            "Something went wrong, `check_polyaxonfile` was called without a polyaxonfile, "
            "a hub component reference or a url."
        )
        if is_cli:
            Printer.error(message, sys_exit=True)
        else:
            raise PolyaxonfileError(message)
    if hub and not to_op:
        message = "Something went wrong, calling hub component `{}` without operation.".format(
            hub
        )
        if is_cli:
            Printer.error(message, sys_exit=True)
        else:
            raise PolyaxonfileError(message)
    if sandbox and not to_op:
        message = "Something went wrong, requesting a sandbox without operation."
        if is_cli:
            Printer.error(message, sys_exit=True)
        else:
            raise PolyaxonfileError(message)
    if shortcuts:
        # Validate inline shortcuts as an overlay before reading or fetching any source.
        try:
            validate_shortcuts(shortcuts)
        except Exception as e:
            message = "Invalid inline options."
            if is_cli:
                handle_cli_error(e, message=message, sys_exit=True)
            else:
                raise PolyaxonfileError(message) from e

    polyaxonfile = to_list(polyaxonfile, check_none=True)

    parsed_params = None
    if params:
        parsed_params = parse_params(params, is_cli=is_cli)
    parsed_hparams = None
    if hparams:
        parsed_hparams = parse_hparams(hparams, is_cli=is_cli)

    if (
        polyaxonfile
        and not any([_is_file(f) for f in polyaxonfile])
        and not any([url, hub])
    ):
        message = "Please pass a valid polyaxonfile, a url, or a component name"
        if is_cli:
            Printer.error(message, sys_exit=True)
        else:
            raise PolyaxonfileError(message)
    # Inline shortcuts are the last overlay, or the whole source.
    if shortcuts:
        polyaxonfile.append(shortcuts)

    try:
        path_context = None
        origin = None

        if url:
            origin = ("urlRef", url)
            plx_file = ConfigSpec.get_from(url, "url").read()
        elif hub:
            origin = ("hubRef", hub)
            plx_file = ConfigSpec.get_from(hub, "hub").read()
        elif polyaxonfile:
            source = polyaxonfile.pop(0)
            python_ref = parse_python_ref(source)
            if python_ref:
                path_context = python_ref[0]
                plx_file, name = read_python_ref(source)
                origin = (
                    "pathRef",
                    "{}:{}".format(os.path.realpath(path_context), name),
                )
                if not isinstance(plx_file, Mapping):
                    plx_file = plx_file.to_dict(include_kind=True, exclude_none=False)
            else:
                # Inline shortcuts have no path to resolve references from.
                if isinstance(source, str):
                    path_context = source
                plx_file = ConfigSpec.read_from(source)
        else:
            # A sandbox without a source starts from an empty operation.
            plx_file = {}

        if is_cli and "version" in plx_file:
            Printer.warning(
                "Polyaxonfile `version` is no longer required. It is retained "
                "for compatibility but ignored by validation."
            )
        plx_file = get_specification(data=plx_file)
        plx_file = collect_references(plx_file, path_context, origin)

        if to_op or hub:
            plx_file = get_op_specification(
                hub=hub,
                config=plx_file,
                params=parsed_params,
                hparams=parsed_hparams,
                matrix_kind=matrix_kind,
                matrix_concurrency=matrix_concurrency,
                matrix_num_runs=matrix_num_runs,
                matrix=matrix,
                presets=presets,
                queue=queue,
                namespace=namespace,
                nocache=nocache,
                cache=cache,
                approved=approved,
                validate_params=validate_params,
                preset_files=polyaxonfile,
                git_init=git_init,
                strict_params=strict_params,
                sandbox=sandbox,
            )
        if verbose and is_cli:
            Printer.success("Polyaxonfile valid")
        if ignore_template:
            plx_file.disable_template()
        if plx_file.is_template():
            template_message = "This polyaxonfile was marked as template by the owner:"
            if plx_file.template.description:
                template_message += "\ntemplate description: {}".format(
                    plx_file.template.description
                )
            if plx_file.template.fields:
                template_message += "\ntemplate fields that need changes: {}".format(
                    plx_file.template.fields
                )
            Printer.warning(template_message)
        return plx_file
    except Exception as e:
        message = "Polyaxonfile is not valid."
        if is_cli:
            handle_cli_error(e, message=message, sys_exit=True)
        else:
            raise PolyaxonfileError(message) from e


def check_polyaxonfile_kind(specification, kind):
    if specification.kind != kind:
        Printer.error(
            "Your polyaxonfile must be of kind: `{}`, received: `{}`.".format(
                kind, specification.kind
            ),
            sys_exit=True,
        )


def get_matrix_info(kind, concurrency, early_stopping=False, **kwargs):
    info = OrderedDict()
    info["Matrix kind"] = kind.lower()
    info["Concurrency"] = (
        "{} runs".format("sequential")
        if concurrency == 1
        else "{} concurrent runs".format(concurrency)
    )
    info["Early stopping"] = "activated" if early_stopping else "deactivated"
    if "num_runs" in kwargs:
        info["Num of runs to create"] = kwargs["num_runs"]

    Printer.dict_tabulate(info)


DEFAULT_POLYAXON_FILE_NAME = [
    "polyaxon",
    "polyaxonci",
    "polyaxon-ci",
    "polyaxon.ci",
    "polyaxonfile",
]

DEFAULT_POLYAXON_FILE_EXTENSION = ["yaml", "yml", "json"]


def check_default_path(path):
    path = os.path.abspath(path)
    for filename in DEFAULT_POLYAXON_FILE_NAME:
        for ext in DEFAULT_POLYAXON_FILE_EXTENSION:
            filepath = os.path.join(path, "{}.{}".format(filename, ext))
            if os.path.isfile(filepath):
                return filepath
