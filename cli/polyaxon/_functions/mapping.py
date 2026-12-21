from itertools import zip_longest
from typing import Any, Iterable, Iterator, List, Optional, Sequence, Tuple

from polyaxon._client.run import RunClient
from polyaxon._flow.component.component import V1Component
from polyaxon._functions.exceptions import ArgumentError, InvocationError, MapError
from polyaxon._functions.operation import get_result
from polyaxon._functions.runs import get_client, wait_for_done
from polyaxon._schemas.lifecycle import LifeCycle


# Runs listed per request
PAGE_SIZE = 100
_MISSING = object()


def get_items(iterables: Sequence[Iterable]) -> Iterator[Tuple]:
    """The arguments of each call: the iterables' items paired by position.

    One at a time: a generator can change an item once it gives the next one.
    Raises at the first item an iterable lacks, so a finite one paired with an
    endless one stops there.
    """
    if not iterables:
        raise ArgumentError("`map` takes at least one iterable.")
    try:
        pairs = zip_longest(*iterables, fillvalue=_MISSING)
    except TypeError as e:
        raise ArgumentError("`map` takes iterables: {}.".format(e)) from None
    for index, item in enumerate(pairs):
        if any(value is _MISSING for value in item):
            raise ArgumentError(
                "`map` takes iterables of the same length: one has {} items, "
                "another more.".format(index)
            )
        yield item


def _list_runs(client: RunClient) -> List[Any]:
    """The map's runs, in input order: it creates them in that order."""
    runs = []
    while True:
        page = client.list_children(
            # A list defaults to the last month's runs
            query="created_at:_any_",
            sort="created_at",
            limit=PAGE_SIZE,
            offset=len(runs),
        )
        results = page.results or []
        runs += results
        if not results or len(runs) >= (page.count or 0):
            return runs


def get_results(
    client: RunClient,
    component: V1Component,
    count: int,
    return_exceptions: bool,
    result_class: Optional[type] = None,
) -> List[Any]:
    """Waits for the map's run, then returns its runs' values in input order."""
    name = component.name
    status, conditions = wait_for_done(client, None)
    try:
        runs = _list_runs(client)
        # The list leaves out how a run ended
        conditions_by_run = {
            run.uuid: get_client(run_uuid=run.uuid).get_statuses()[1]
            for run in runs
            if not LifeCycle.succeeded(run.status)
        }
    except Exception as e:
        raise InvocationError(
            "{} (run `{}`) ended, but reading its runs failed: {}.".format(
                name, client.run_uuid, type(e).__name__
            ),
            run_uuid=client.run_uuid,
            status=status,
        ) from e
    if len(runs) != count:
        # It failed or stopped before it made its runs
        if not LifeCycle.succeeded(status):
            get_result(component, client.run_uuid, status, conditions, None)
        raise InvocationError(
            "{} (run `{}`) made {} runs for {} items.".format(
                name, client.run_uuid, len(runs), count
            ),
            run_uuid=client.run_uuid,
            status=status,
        )

    results, errors = [], {}
    for index, run in enumerate(runs):
        run_conditions = conditions_by_run.get(run.uuid)
        try:
            value = get_result(
                component,
                run.uuid,
                run.status,
                run_conditions,
                run.outputs,
                result_class,
            )
        except InvocationError as e:
            value = errors[index] = e
        results.append(value)

    if errors and not return_exceptions:
        index, first = next(iter(errors.items()))
        raise MapError(
            "{} (run `{}`): {} of {} runs didn't succeed; item {}: {}".format(
                name, client.run_uuid, len(errors), count, index, first
            ),
            run_uuid=client.run_uuid,
            status=status,
            results=results,
            errors=errors,
            run_uuids=[run.uuid for run in runs],
        )
    return results
