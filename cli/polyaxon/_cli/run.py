from collections import namedtuple
import sys
import time
from typing import TYPE_CHECKING, Dict, List, Optional

import click
from urllib3.exceptions import HTTPError

from clipped.formatting import Printer
from polyaxon._cli.options import OPTIONS_NAME, OPTIONS_PROJECT, PolyaxonfilePath
from polyaxon._utils.cli_constants import DEFAULT_SYMLINK_MODE, SYMLINK_MODES
from polyaxon.logger import clean_outputs


if TYPE_CHECKING:
    from polyaxon._flow.operations.operation import V1Operation
    from polyaxon._runner.kinds import RunnerKind


class RunWatchSpec(namedtuple("RunWatchSpec", "uuid name")):
    pass


def _run(
    ctx,
    name: str,
    owner: str,
    team: Optional[str],
    project_name: str,
    description: str,
    tags: List[str],
    op_spec: "V1Operation",
    log: bool,
    shell: bool,
    upload: bool,
    upload_to: str,
    upload_from: str,
    watch: bool,
    approve_after: Optional[int] = None,
    output: Optional[str] = None,
    local: Optional[bool] = False,
    executor: Optional["RunnerKind"] = None,
    symlink_mode: Optional[str] = None,
    symlink_report_limit: int = 20,
):
    from polyaxon._cli.dashboard import get_dashboard_url, get_project_subpath_url
    from polyaxon._cli.errors import handle_cli_error
    from polyaxon._cli.operations import (
        approve,
        execute as run_execute,
        get_op_agent_host,
        logs as run_logs,
        shell as run_shell,
        statuses,
        upload as run_upload,
    )
    from polyaxon._cli.utils import handle_output
    from polyaxon._client.run import RunClient
    from polyaxon._client.uploads import get_build
    from polyaxon._constants.globals import DEFAULT_UPLOADS_PATH
    from polyaxon._constants.metadata import META_UPLOAD_ARTIFACTS
    from polyaxon._flow.run.enums import V1RunPending
    from polyaxon._managers.run import RunConfigManager
    from polyaxon._polyaxonfile import CompiledOperationSpecification
    from polyaxon._schemas.lifecycle import ManagedBy
    from polyaxon._utils import cache
    from polyaxon._utils.fqn_utils import get_owner_team_space
    from polyaxon.exceptions import ApiException

    polyaxon_client = RunClient(
        owner=owner, project=project_name, manual_exceptions_handling=True
    )

    owner_team = get_owner_team_space(owner, team)
    project_url = get_project_subpath_url(owner, team, project_name)

    def get_instance_info(r):
        rn = (
            f"[white]{r.name}[/white]@[white]{r.uuid}[/white]"
            if r.name
            else f"[white]{r.uuid}[/white]"
        )
        return f"[white]{owner}[/white]/[white]{project_name}[/white]:{rn}"

    def cache_run(data):
        config = polyaxon_client.client.sanitize_for_serialization(data)
        cache.cache(
            config_manager=RunConfigManager,
            config=config,
            owner=owner,
            project=project_name,
        )

    def create_run(
        managed_by: Optional[ManagedBy] = ManagedBy.AGENT,
        meta_info: Optional[Dict] = None,
        pending: Optional[str] = None,
    ):
        try:
            response = polyaxon_client.create(
                name=name,
                description=description,
                tags=tags,
                content=op_spec,
                managed_by=managed_by,
                meta_info=meta_info,
                pending=pending,
            )
            host_kwargs = get_op_agent_host(response.settings)
            run_url = get_dashboard_url(
                subpath="{}/runs/{}".format(project_url, response.uuid), **host_kwargs
            )
            if output:
                response_data = polyaxon_client.client.sanitize_for_serialization(
                    response
                )
                response_data["url"] = run_url
                handle_output(response_data, output)
                return
            Printer.success(
                "A new run was created: {}".format(get_instance_info(response))
            )

            cache_run(response)
            Printer.print("You can view this run on Polyaxon UI: {}".format(run_url))

            return response
        except (ApiException, HTTPError) as e:
            handle_cli_error(
                e,
                message="Could not create a run.",
                http_messages_mapping={
                    404: "Make sure you have a project initialized in your current workdir, "
                    "otherwise you need to pass a project with `-p/--project`. "
                    "The project {}/{} does not exist.".format(owner, project_name)
                },
            )
            sys.exit(1)

    def execute_run_locally(run_uuid: str):
        ctx.obj = {
            "show_context": ctx.obj.get("show_context", False),
            "project": "{}/{}".format(owner_team, project_name),
            "run_uuid": run_uuid,
            "executor": executor,
        }
        ctx.invoke(run_execute)

    def watch_run_statuses(run_uuid: str):
        ctx.obj = {
            "show_context": ctx.obj.get("show_context", False),
            "project": "{}/{}".format(owner_team, project_name),
            "run_uuid": run_uuid,
        }
        ctx.invoke(statuses, watch=True)

    def watch_run_logs(run_uuid: str):
        ctx.obj = {
            "show_context": ctx.obj.get("show_context", False),
            "project": "{}/{}".format(owner_team, project_name),
            "run_uuid": run_uuid,
        }
        ctx.invoke(run_logs)

    def start_run_shell(run_uuid: str):
        ctx.obj = {
            "show_context": ctx.obj.get("show_context", False),
            "project": "{}/{}".format(owner_team, project_name),
            "run_uuid": run_uuid,
        }
        ctx.invoke(run_shell)

    def upload_run(run_uuid: str, path_from: str, path_to: str, mode: str):
        ctx.obj = {
            "show_context": ctx.obj.get("show_context", False),
            "project": "{}/{}".format(owner_team, project_name),
            "run_uuid": run_uuid,
        }
        ctx.invoke(
            run_upload,
            path_to=path_to,
            path_from=path_from,
            sync_failure=True,
            symlink_mode=mode,
            symlink_report_limit=symlink_report_limit,
        )

    def upload_mounts(run_uuid: str):
        compiled_spec = CompiledOperationSpecification.read(run_instance.content)
        # The flag, else the spec's
        mode = symlink_mode or compiled_spec.symlink_mode or DEFAULT_SYMLINK_MODE
        if upload:
            upload_run(
                build_uuid or run_instance.uuid,
                path_to=upload_to,
                path_from=upload_from,
            )

        mounts = compiled_spec.get_resolved_mount()
        for mount in mounts:
            upload_run(
                run_uuid, path_from=mount.path_from, path_to=mount.path_to, mode=mode
            )

        if approve_after and approve_after > 0:
            Printer.print(f"Waiting {approve_after}s to approve the run...")
            time.sleep(approve_after)
        ctx.invoke(approve)

    if not output:
        Printer.print("Creating a new run...")
    managed_by = ManagedBy.AGENT
    run_meta_info = None
    if local:
        managed_by = ManagedBy.CLI
    if upload:
        upload_to = upload_to or DEFAULT_UPLOADS_PATH
        run_meta_info = run_meta_info or {}
        run_meta_info[META_UPLOAD_ARTIFACTS] = upload_to

    is_uploading = upload or op_spec.has_mount()
    run_instance = create_run(
        managed_by=managed_by,
        meta_info=run_meta_info,
        pending=V1RunPending.UPLOAD if is_uploading else None,
    )
    if not run_instance:
        return

    runs_to_watch = [RunWatchSpec(run_instance.uuid, run_instance.name)]

    build = get_build(run_instance)
    build_uuid = build.get("uuid") if build else None
    if build:
        runs_to_watch.insert(0, RunWatchSpec(build_uuid, build.get("name")))

    if is_uploading:
        # With `-o`, stdout holds only the run's data: progress goes to stderr
        with redirect_stdout(sys.stderr) if output else nullcontext():
            upload_mounts(build_uuid or run_instance.uuid)
    if output:
        return

    if local:
        for instance in runs_to_watch:
            execute_run_locally(instance.uuid)

    # Check if we need to invoke logs
    if watch:
        for instance in runs_to_watch:
            Printer.header(f"Starting watch for run: {get_instance_info(instance)}")
            watch_run_statuses(instance.uuid)
    if log:
        for instance in runs_to_watch:
            Printer.header(f"Starting logs for run: {get_instance_info(instance)}")
            watch_run_logs(instance.uuid)
    if shell:
        for instance in runs_to_watch:
            Printer.header(
                f"Starting shell session for run: {get_instance_info(instance)}",
            )
            start_run_shell(instance.uuid)


@click.command()
@click.option(*OPTIONS_PROJECT["args"], **OPTIONS_PROJECT["kwargs"])
@click.option(
    "-f",
    "--file",
    "polyaxonfile",
    multiple=True,
    type=click.Path(exists=True),
    help="The polyaxonfiles to run.",
)
@click.option(
    "-pm",
    "--python-module",
    type=str,
    help="The python module containing the polyaxonfile to run.",
)
@click.option(
    "--url",
    type=str,
    help="The url containing the polyaxonfile to run.",
)
@click.option(
    "--hub",
    type=str,
    help="The Component Hub name containing the polyaxonfile to run.",
)
@click.option(
    "--image",
    type=str,
    help="The image to run, shortcut for `container: {image: ...}`. "
    "Without -f/-pm/--url/--hub, the run is defined inline and the default "
    "polyaxonfile is not read; use `-f polyaxonfile.yaml --image ...` to change "
    "its image. Inline options apply after the files.",
)
@click.option(
    "--cmd",
    multiple=True,
    type=str,
    help="A shell line to run, shortcut for `cmd`. Can be specified multiple times; "
    "the lines run as one /bin/sh script with `set -e`.",
)
@click.option(
    "--env",
    metavar="NAME=VALUE",
    multiple=True,
    help="An environment variable of the main container, shortcut for `env`. "
    "Can be specified multiple times.",
)
@click.option(
    "--cpu",
    type=str,
    help="CPU request, or request..limit, shortcut for `resources.cpu`, "
    "e.g. `500m..1`.",
)
@click.option(
    "--memory",
    type=str,
    help="Memory request, or request..limit, shortcut for `resources.memory`, "
    "e.g. `512Mi..1Gi`.",
)
@click.option(
    "--gpu",
    type=str,
    help="GPU count, or request..limit, shortcut for `resources.gpu`, e.g. `1`.",
)
@click.option(
    "--port",
    "--ports",
    "ports",
    multiple=True,
    type=str,
    help="Ports to expose, shortcut for `service.ports`; a run without a runtime "
    "becomes a service. Comma-separated values, can be specified multiple times, "
    "e.g. `--ports 80,443`.",
)
@click.option(
    "--sandbox",
    is_flag=True,
    default=False,
    help="Enable `plugins.sandbox` (exec, filesystem and PTY API) on a service run. "
    "Without -f/-pm/--url/--hub or a default polyaxonfile, the inline run is a "
    "service; other kinds and matrix runs are rejected, never converted. "
    "It does not change which polyaxonfile is read.",
)
@click.option(
    *OPTIONS_NAME["args"],
    type=str,
    help="Name to give to this run, must be unique within the project, could be none.",
)
@click.option("--tags", type=str, help="Tags of this run (comma separated values).")
@click.option("--description", type=str, help="The description to give to this run.")
@click.option(
    "--shell",
    "-s",
    is_flag=True,
    default=False,
    help="To start a shell session after scheduling the run.",
)
@click.option(
    "--log",
    "--logs",
    "-l",
    is_flag=True,
    default=False,
    help="To start logging after scheduling the run.",
)
@click.option(
    "--upload",
    "-u",
    is_flag=True,
    default=False,
    help="Upload the current working directory to run's artifacts path "
    "as an init context before scheduling the run. "
    "Uploads to 'uploads/' by default.",
)
@click.option(
    "--mount",
    "-m",
    "mounts",
    multiple=True,
    type=str,
    help="Mount local paths to run artifacts. "
    "Syntax: './src:dest' or './src' (defaults to 'uploads/' destination). "
    "Can be specified multiple times. "
    "Examples: -m ./code -m ./data:datasets -m ./models:models",
)
@click.option(
    "--upload-from",
    "-u-from",
    type=str,
    help="The path to upload from relative the current location (or absolute path), "
    "Note that this must be a valid path, or the CLI will raise an error. "
    "Defaults to the current path.",
)
@click.option(
    "--upload-to",
    "-u-to",
    type=str,
    help="The path to upload to relative the run's root context."
    "To upload to root path you can use `/`, "
    "otherwise the values should start without the separator, "
    "e.g. `uploads`, `code`, `dataset/images/values`, ...",
)
@click.option(
    "--symlink-mode",
    type=click.Choice(SYMLINK_MODES),
    help="Directory uploads via --upload or mounts: skip omits links; resolve-safe "
    "uploads internal target contents; resolve-all also includes external targets; "
    "error rejects links. Skipped links are reported in a warning. Defaults to the "
    "polyaxonfile's `symlinkMode`, else skip.",
)
@click.option(
    "--symlink-report-limit",
    type=click.IntRange(min=0),
    default=20,
    show_default=True,
    help="Maximum symlinks listed per directory upload. Use 0 for totals only.",
)
@click.option(
    "--watch",
    "-w",
    is_flag=True,
    default=False,
    help="To start statuses watch loop after scheduling the run.",
)
@click.option(
    "--local",
    is_flag=True,
    default=False,
    help="To start the run locally, with `docker` environment as default.",
)
@click.option(
    "--executor",
    "-exc",
    type=str,
    help="The local executor to use, possible values are: docker, k8s, process.",
)
@click.option(
    "--params",
    "--param",
    "-P",
    metavar="NAME=VALUE",
    multiple=True,
    help="A parameter to override the default params of the run, "
    "form `-P name=value` or `--param name=value`.",
)
@click.option(
    "--strict-params/--no-strict-params",
    default=None,
    help="Set the operation's strict parameter policy. Strict mode requires "
    "undeclared params to set contextOnly: true. Defaults to the specification's "
    "policy; a strict component remains strict.",
)
@click.option(
    "--hparams",
    "--hparam",
    "-HP",
    metavar="NAME=VALUE",
    multiple=True,
    help="A hyper-parameter to override the default params of the run, "
    "form: -HP name='range:start:stop:step' "
    "or -HP name='range:[start,stop,step]' "
    "or -HP name='choice:[v1,v2,v3,...]'",
)
@click.option(
    "--matrix-kind", type=str, help="Matrix kind if hparams are provided, default grid."
)
@click.option(
    "--matrix-concurrency",
    type=int,
    help="Matrix concurrency if hparams are provided, default 1.",
)
@click.option(
    "--matrix-num-runs",
    type=int,
    help="Matrix maximum number of runs to create, default all.",
)
@click.option("--presets", type=str, help="Name of the presets to use for this run.")
@click.option(
    "--queue",
    "-q",
    type=str,
    help="Name of the queue to use for this run. "
    "If the name is not namespaced by the agent name the default agent is used: "
    "queue-name or agent-name/queue-name",
)
@click.option(
    "--namespace",
    "-ns",
    type=str,
    help="Namespace to use for this run. By default it will use the agent's namespace.",
)
@click.option(
    "--nocache",
    is_flag=True,
    default=False,
    help="[DEPRECATED] Please use '--cache=f' instead. "
    "Disable cache check before starting this operation.",
)
@click.option(
    "--cache",
    help="To enable/disable cache check before starting this operation, "
    "similar to 'cache: {disable: true/false}'. "
    "Can be used with yes/no, y/n, false/true, f/t, 1/0. "
    "e.g. '--cache=1', '--cache=yes', '--cache=false', '--cache=t', ...",
)
@click.option(
    "--approved",
    "-ap",
    help="To enable/disable human in the loop validation without changing the polyaxonfile, "
    "similar to 'isApproved: true/false'. "
    "Can be used with yes/no, y/n, false/true, f/t, 1/0. "
    "e.g. '--approved=1', '--approved=yes', '--approved=false', '--approved=t', ...",
)
@click.option(
    "--approve-after",
    "-aa",
    type=int,
    help="To delay or automatically approve a run after a certain number of seconds.",
)
@click.option(
    "--git-preset",
    is_flag=True,
    default=False,
    help="A flag to enable automatic injection of a git initializer as a preset "
    "using the initialized git connection.",
)
@click.option(
    "--git-revision",
    type=str,
    help="If provided, Polyaxon will use this git revision "
    "instead of trying to detected and use the latest commit. "
    "The git revision could be a commit or a branch or any valid tree-ish. "
    "This flag is only used when the repo is initialized with: "
    "`polyaxon init [--git-connection] [--git-url]`",
)
@click.option(
    "--ignore-template",
    is_flag=True,
    default=False,
    help="If provided, Polyaxon will ignore template definition and "
    "submit the manifest to be checked by the API.",
)
@click.option(
    "--output",
    "-o",
    type=str,
    help="Optional flag to print the response as a json object or store the response as json file."
    "Example `-o json` or `-o path=./data.json`",
)
@click.pass_context
@clean_outputs
def run(
    ctx,
    project,
    polyaxonfile,
    python_module,
    url,
    hub,
    image,
    cmd,
    env,
    cpu,
    memory,
    gpu,
    ports,
    sandbox,
    name,
    tags,
    description,
    shell,
    log,
    upload,
    mounts,
    upload_from,
    upload_to,
    watch,
    local,
    executor,
    params,
    strict_params,
    hparams,
    matrix_kind,
    matrix_concurrency,
    matrix_num_runs,
    presets,
    queue,
    namespace,
    nocache,
    cache,
    approved,
    approve_after,
    git_preset,
    git_revision,
    ignore_template,
    output,
    symlink_mode,
    symlink_report_limit,
):
    """Run polyaxonfile specification.

    \b
    Symlink handling: /docs/iterative-process/iterate-with-cli-local-code/#directory-upload-symlinks

    Examples:

    \b
    $ polyaxon run -f file -f file_override ...

    Run and set description and tags for this run

    \b
    $ polyaxon run -f file --description="Description of the current run" --tags="foo, bar, moo"

    Run and set a unique name for this run

    \b
    polyaxon run --name=foo

    Run for a specific project

    \b
    $ polyaxon run -p project1 -f file.yaml

    Run with updated params

    \b
    $ polyaxon run -p project1 -f file.yaml -P param1=234.2 -P param2=relu

    Flags such as -P and --queue apply after the files and inline options

    \b
    $ polyaxon run -f file.yaml -f override.yaml -P lr=0.1 --queue gpu-b

    Run an image without a polyaxonfile

    \b
    $ polyaxon run --image busybox:1.36 --cmd 'echo "$MESSAGE"' --env MESSAGE=hello --cpu 500m..1 --memory 512Mi..1Gi

    Change the resources of a polyaxonfile, inline options apply after the files

    \b
    $ polyaxon run -f file.yaml --cpu 2 --memory 4Gi

    Start a sandbox service, or enable the sandbox on a service polyaxonfile

    \b
    $ polyaxon run --sandbox --image python:3.12
    $ polyaxon run -f service.yaml --sandbox

    If a python file contains a component main, you can run that component

    \b
    $ polyaxon run -pm path/to/my-component.py


    If a python file contains more than one component, you can specify the component to run

    \b
    $ polyaxon run -pm path/to/my-component.py:componentA


    Uploading current folder to the default uploads path

    \b
    $ polyaxon run ... -u

    Uploading from a subfolder to a custom path

    \b
    $ polyaxon run ... -u -u-from ./code -u-to code

    Uploading the contents of symlinks whose targets are inside the upload directory

    \b
    $ polyaxon run ... -u --symlink-mode resolve-safe

    Mounting multiple paths using -m

    \b
    $ polyaxon run ... -m ./src:code -m ./data:datasets -m ./models
    """
    from clipped.utils import git as git_utils
    from clipped.utils.validation import validate_tags
    from polyaxon._cli.context import resolve_project
    from polyaxon._managers.git import GitConfigManager
    from polyaxon._polyaxonfile import (
        check_polyaxonfile,
        get_shortcuts,
        parse_env,
        parse_ports,
    )

    ctx.obj = ctx.obj or {}

    if log and shell:
        Printer.error(
            "You can't use `--logs` and `--shell` at the same, please keep one option.",
            sys_exit=True,
        )
    if cache and nocache:
        Printer.error(
            "You can't use `--cache` and `--nocache` at the same.", sys_exit=True
        )
    if sandbox and local:
        Printer.error(
            "You can't use `--sandbox` with `--local`, sandboxes run on the cluster.",
            sys_exit=True,
        )
    if nocache:
        Printer.error(
            "'--nocache' is DEPRECATED and will be removed in the future, "
            "please use '--cache=f' instead.",
        )
    if (upload_to or upload_from) and not upload:
        upload = True
    # Click passes omitted repeatable options as empty tuples: not empty shortcuts.
    shortcuts = get_shortcuts(
        image=image,
        cmd=list(cmd) or None,
        env=parse_env(env) if env else None,
        cpu=cpu,
        memory=memory,
        gpu=gpu,
        ports=parse_ports(ports) if ports else None,
    )

    git_init = None
    if git_preset or git_revision:
        # Check that the current path was initialized
        if not GitConfigManager.is_initialized():
            Printer.error(
                "You can't use `--git-preset [--git-revision]`, "
                "the current path is not initialized with a valid git connection or a git url, "
                "please run `polyaxon init [--git-connection] [--git-url]` "
                "to set a valid git configuration.",
                sys_exit=True,
            )
        git_init = GitConfigManager.get_config()
        if git_revision:
            git_init.git.revision = git_revision
        elif git_utils.is_git_initialized(path="."):
            if git_utils.is_dirty(path="."):
                Printer.warning(
                    "Polyaxon detected uncommitted changes in the current git repo!"
                )
            commit_hash = git_utils.get_commit()
            git_init.git.revision = commit_hash
        else:
            Printer.warning(
                "Polyaxon could not find a valid git repo, "
                "and will not add the current commit to the git initializer."
            )

    presets = validate_tags(presets)

    op_spec = check_polyaxonfile(
        polyaxonfile=polyaxonfile,
        python_module=python_module,
        url=url,
        hub=hub,
        params=params,
        strict_params=strict_params,
        hparams=hparams,
        matrix_kind=matrix_kind,
        matrix_concurrency=matrix_concurrency,
        matrix_num_runs=matrix_num_runs,
        presets=presets,
        queue=queue,
        namespace=namespace,
        cache=cache,
        nocache=nocache,
        approved=approved,
        verbose=False,
        git_init=git_init,
        ignore_template=ignore_template,
        shortcuts=shortcuts,
        sandbox=sandbox,
    )

    if ignore_template:
        op_spec.disable_template()
    if op_spec.is_template():
        Printer.print("Please customize the specification or disable the template!")
        sys.exit(1)

    owner, team, project_name = resolve_project(
        project,
        is_cli=True,
        show_context=ctx.obj.get("show_context", False),
    )
    tags = validate_tags(tags, validate_yaml=True)

    # Handle CLI uploads - merge with polyaxonfile mount section
    cli_mounts = list(mounts) if mounts else []

    if cli_mounts:
        existing_mount = list(op_spec.mount) if op_spec.mount else []
        op_spec.mount = existing_mount + cli_mounts

    _run(
        ctx=ctx,
        name=name,
        owner=owner,
        team=team,
        project_name=project_name,
        description=description,
        tags=tags,
        op_spec=op_spec,
        log=log,
        upload=upload,
        upload_to=upload_to,
        upload_from=upload_from,
        watch=watch,
        approve_after=approve_after,
        output=output,
        shell=shell,
        local=local,
        executor=executor,
        symlink_mode=symlink_mode,
        symlink_report_limit=symlink_report_limit,
    )
