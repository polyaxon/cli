import sys
import traceback

import click


@click.group(hidden=True)
def fn():
    """Internal commands for `@op` functions."""


@fn.command()
@click.option(
    "--ref",
    required=True,
    help="The function to run: `module:function` or `path/to/script.py:function`.",
)
def worker(ref):
    """Run an `@op` function with its run's inputs and publish the result."""
    from polyaxon._functions.worker import run_worker, write_termination_message

    try:
        run_worker(ref)
    # `sys.exit(0)` in the function would otherwise exit 0 with no result.
    except (Exception, SystemExit) as e:
        traceback.print_exc()
        write_termination_message(e)
        sys.exit(1)
