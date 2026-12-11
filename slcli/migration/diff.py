"""Compare discovered source resources with what migrations wrote to the destination.

A diff reads both servers and changes neither. Each discovered source resource
is matched by source ID with the copies that any migration from the same source
created in the destination workspace its source workspace maps to.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from enum import Enum
from typing import (
    Callable,
    Dict,
    Iterable,
    List,
    Literal,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    TypeVar,
)

from pydantic import BaseModel, ConfigDict

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID
from slcli.migration.global_reconciliation import (
    Annotated,
    Discovered,
    source_id,
    source_ids_by_destination,
)
from slcli.migration.schema import VersionedModel

NOT_MIGRATED = "not migrated"


class _Persisted(BaseModel):
    model_config = ConfigDict(frozen=True)


class DiffState(str, Enum):
    """How completely a source resource was migrated."""

    COMPLETE = "complete"
    MISSING = "missing"
    INCOMPLETE = "incomplete"
    CONFLICTING = "conflicting"
    """More than one destination copy has the resource's source ID."""


class MigratedCopy(_Persisted):
    """A destination resource that a migration created from a source resource."""

    destination_id: str
    migration_id: Optional[str]
    complete: bool = True
    file_ids: Tuple[str, ...] = ()
    """Destination files the copy links to."""
    unresolved_file_ids: Tuple[str, ...] = ()
    """Source files the migration could not link."""


class ItemDiff(_Persisted):
    """A source resource and the copies migrations created of it; usually zero or one."""

    source_id: str
    workspace: str
    state: DiffState
    migrated_copies: Tuple[MigratedCopy, ...] = ()


Check = Literal["steps", "linked-files-missing", "source-files-unlinked"]


class Inconsistency(_Persisted):
    """A complete copy whose related resources differ from its source's."""

    source_id: str
    destination_id: str
    check: Check
    detail: str


class ResourceDiff(_Persisted):
    """The diff of one resource type."""

    items: Tuple[ItemDiff, ...] = ()
    destination_origins: Dict[str, int] = {}
    """Resources in the compared destination workspaces by source hostname, or
    ``NOT_MIGRATED``."""
    inconsistencies: Tuple[Inconsistency, ...] = ()
    unmatched_destination_ids: Tuple[str, ...] = ()
    """Destination resources that are not migrated copies of the discovered items."""

    @property
    def differences(self) -> Tuple[ItemDiff, ...]:
        """Return the items that are not complete."""
        return tuple(item for item in self.items if item.state is not DiffState.COMPLETE)


class MigrationDiff(VersionedModel):
    """The diff of every compared resource type."""

    model_config = ConfigDict(frozen=True)

    source_hostname: str
    files: ResourceDiff = ResourceDiff()
    products: ResourceDiff = ResourceDiff()
    results: ResourceDiff = ResourceDiff()

    @property
    def resources(self) -> Dict[str, ResourceDiff]:
        """Return each resource type's diff by display name."""
        return {"Files": self.files, "Products": self.products, "Results": self.results}

    @property
    def has_differences(self) -> bool:
        """Return whether any resource is not complete or is inconsistent."""
        return any(
            resource.differences or resource.inconsistencies for resource in self.resources.values()
        )


class DestinationRecord(Annotated, Protocol):
    """A destination resource with an ID and migration annotations."""

    @property
    def id(self) -> str:
        """Return the destination ID."""
        ...


@dataclass(frozen=True)
class DiffScope:
    """The source whose migrations a diff matches and where their copies live.

    Attributes:
        source_hostname: Source server whose migrated resources are matched.
        destination_workspace_ids: Existing destination workspace IDs by source
            workspace name. Items of a workspace missing from the destination
            are all missing.
    """

    source_hostname: str
    destination_workspace_ids: Mapping[str, str]


_R = TypeVar("_R", bound=DestinationRecord)

WorkspaceQuery = Callable[[str], Iterable[_R]]
"""Every record in one destination workspace."""


@dataclass(frozen=True)
class DestinationScan:
    """What one pass over the destination workspaces found."""

    origins: Mapping[str, int]
    migrated_copies: Mapping[str, Sequence[MigratedCopy]]
    """Migrated copies of the discovered items by source ID."""
    unmatched: Sequence[str]
    """IDs of every other destination record."""


def scan_destination(
    items: Iterable[Discovered],
    scope: DiffScope,
    query: WorkspaceQuery[_R],
    to_migrated_copy: Callable[[_R], MigratedCopy],
) -> DestinationScan:
    """Stream every record in each destination workspace once.

    Every record is counted by origin. Besides migrated copies of the items, only the
    IDs of other records are kept, which are few when the destination was migrated.
    """
    source_ids = source_ids_by_destination(items, scope.destination_workspace_ids)
    origins: Counter[str] = Counter()
    migrated_copies: Dict[str, List[MigratedCopy]] = defaultdict(list)
    unmatched: List[str] = []
    for workspace_id in sorted(set(scope.destination_workspace_ids.values())):
        expected = source_ids.get(workspace_id, frozenset())
        for record in query(workspace_id):
            origin = record.properties.get(SOURCE_HOSTNAME) or NOT_MIGRATED
            origins[origin] += 1
            if origin == scope.source_hostname and record.properties.get(SOURCE_ID) in expected:
                migrated_copies[source_id(record)].append(to_migrated_copy(record))
            else:
                unmatched.append(record.id)
    return DestinationScan(
        origins=dict(origins), migrated_copies=dict(migrated_copies), unmatched=unmatched
    )


def migrated_copy(
    record: DestinationRecord,
    complete: bool = True,
    file_ids: Tuple[str, ...] = (),
    unresolved_file_ids: Tuple[str, ...] = (),
) -> MigratedCopy:
    """Return a record as a copy, recording the migration that created it."""
    return MigratedCopy(
        destination_id=record.id,
        migration_id=record.properties.get(MIGRATION_ID),
        complete=complete,
        file_ids=file_ids,
        unresolved_file_ids=unresolved_file_ids,
    )


def resource_diff(items: Iterable[Discovered], scan: DestinationScan) -> ResourceDiff:
    """Classify each item by its migrated copies in a destination scan."""
    return ResourceDiff(
        items=tuple(
            _item_diff(item, tuple(scan.migrated_copies.get(item.id, ()))) for item in items
        ),
        destination_origins=dict(scan.origins),
        unmatched_destination_ids=tuple(scan.unmatched),
    )


def _item_diff(item: Discovered, migrated_copies: Tuple[MigratedCopy, ...]) -> ItemDiff:
    return ItemDiff(
        source_id=item.id,
        workspace=item.workspace,
        state=_state(migrated_copies),
        migrated_copies=migrated_copies,
    )


def _state(migrated_copies: Tuple[MigratedCopy, ...]) -> DiffState:
    if not migrated_copies:
        return DiffState.MISSING
    if len(migrated_copies) > 1:
        return DiffState.CONFLICTING
    return DiffState.COMPLETE if migrated_copies[0].complete else DiffState.INCOMPLETE
