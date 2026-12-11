"""Global reconciliation: plan around what earlier migrations already wrote.

Planning reads each destination workspace for resources that other migrations
from the same source created, so a new migration leaves them out instead of
writing them again. Planning never changes the destination.

Batch-wise reconciliation, in contrast, runs while a migration applies its plan
and finds what that migration itself wrote before it was interrupted.
"""

from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    Iterable,
    Iterator,
    Mapping,
    Protocol,
    Sequence,
    Tuple,
    TypeVar,
)

from slcli.migration.annotations import MIGRATION_ID, SOURCE_ID


class Discovered(Protocol):
    """A discovered source resource and the source workspace it migrates from."""

    @property
    def id(self) -> str:
        """Return the source ID."""
        ...

    @property
    def workspace(self) -> str:
        """Return the source workspace name."""
        ...


class Annotated(Protocol):
    """A destination resource that may carry migration annotations."""

    @property
    def properties(self) -> Mapping[str, Any]:
        """Return the resource properties."""
        ...


_D = TypeVar("_D", bound=Discovered)
_A = TypeVar("_A", bound=Annotated)

MigratedFromQuery = Callable[[str, str], Iterable[_A]]
"""Destination records annotated with a source hostname, in one destination workspace."""


@dataclass(frozen=True)
class ReconciliationScope:
    """Where and against whose writes one migration reconciles.

    Attributes:
        migration_id: The planning migration; its own writes are left to
            batch-wise reconciliation.
        source_hostname: Source server whose migrated resources are matched.
        destination_workspace_ids: Existing destination workspace IDs by source
            workspace name. A workspace missing from the destination has nothing
            to reconcile.
    """

    migration_id: str
    source_hostname: str
    destination_workspace_ids: Mapping[str, str]


def previously_migrated(
    items: Sequence[_D], scope: ReconciliationScope, query: MigratedFromQuery[_A]
) -> Iterator[_A]:
    """Yield destination records that other migrations created from these items.

    Each destination workspace is queried once and streamed, keeping only the
    records whose source ID belongs to an item that migrates to that workspace.
    """
    by_workspace = source_ids_by_destination(items, scope.destination_workspace_ids)
    for workspace_id, source_ids in by_workspace.items():
        yield from (
            record
            for record in query(scope.source_hostname, workspace_id)
            if record.properties.get(MIGRATION_ID) != scope.migration_id
            and record.properties.get(SOURCE_ID) in source_ids
        )


def source_ids_by_destination(
    items: Iterable[Discovered], destination_workspace_ids: Mapping[str, str]
) -> Dict[str, FrozenSet[str]]:
    """Group item IDs by the existing destination workspace each item migrates to.

    Several source workspaces may share one destination workspace. Items whose
    destination workspace does not exist are left out.
    """
    destinations = sorted(
        (workspace_id, item.id)
        for item in items
        if (workspace_id := destination_workspace_ids.get(item.workspace))
    )
    return {
        workspace_id: frozenset(item_id for _, item_id in group)
        for workspace_id, group in groupby(destinations, key=itemgetter(0))
    }


def split(
    items: Iterable[_D], migrated_ids: Collection[str]
) -> Tuple[Tuple[_D, ...], Tuple[_D, ...]]:
    """Split items into those left to migrate and those migrated previously."""
    items = tuple(items)
    return (
        tuple(item for item in items if item.id not in migrated_ids),
        tuple(item for item in items if item.id in migrated_ids),
    )


def source_id(record: Annotated) -> str:
    """Return the source ID a migrated destination record was created from."""
    return str(record.properties[SOURCE_ID])
