"""Compare discovered source resources with what migrations wrote to the destination.

A diff reads both servers and changes neither. Each discovered source resource
is matched by source ID with the copies that any migration from the same source
created in the destination workspace its source workspace maps to.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from itertools import islice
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

from pydantic import AwareDatetime, BaseModel, ConfigDict

from slcli.migration.annotations import MIGRATION_ID, SOURCE_HOSTNAME, SOURCE_ID, STARTED_AT
from slcli.migration.global_reconciliation import (
    Annotated,
    Discovered,
    source_id,
    source_ids_by_destination,
)
from slcli.migration.schema import VersionedModel

NOT_MIGRATED = "not migrated"
UNKNOWN_MIGRATION = "unknown"
MAX_SAVED_DIFFERENCES = 1000
"""Most items of each kind a resource diff keeps; the rest are only counted.

A diff of a large, unmigrated scope can flag millions of items, which neither a terminal
nor the saved diff should hold.
"""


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
    migrated_at: Optional[AwareDatetime] = None
    complete: bool = True
    file_ids: Tuple[str, ...] = ()
    """Destination files the copy links to."""
    unresolved_file_ids: Tuple[str, ...] = ()
    """Source files the migration could not link."""


class ItemDiff(_Persisted):
    """A source resource and the copies migrations created of it; usually zero or one."""

    source_id: str
    name: str
    """Readable name, such as a file name or a product part number."""
    workspace: str
    state: DiffState
    migrated_copies: Tuple[MigratedCopy, ...] = ()


Check = Literal["steps", "linked-files-missing", "source-files-unlinked"]


class Inconsistency(_Persisted):
    """A complete copy whose related resources differ from its source's."""

    source_id: str
    name: str
    destination_id: str
    check: Check
    detail: str = ""
    file_ids: Tuple[str, ...] = ()


class MigrationCopies(_Persisted):
    """The destination copies one migration created."""

    copies: int = 0
    started_at: Optional[AwareDatetime] = None
    """Earliest annotated write time, when any copy records one."""


class ResourceDiff(_Persisted):
    """The diff of one resource type.

    Everything is counted, but only the first ``MAX_SAVED_DIFFERENCES`` flagged items,
    inconsistencies, and destination-only IDs are kept.
    """

    compared: int = 0
    state_counts: Dict[DiffState, int] = {}
    differences: Tuple[ItemDiff, ...] = ()
    """Items that are not complete."""
    inconsistency_count: int = 0
    inconsistencies: Tuple[Inconsistency, ...] = ()
    migrations: Dict[str, MigrationCopies] = {}
    """Copies of the compared items by the migration that created them."""
    destination_origins: Dict[str, int] = {}
    """Resources in the compared destination workspaces by source hostname, or
    ``NOT_MIGRATED``."""
    unmatched_destination_count: int = 0
    unmatched_destination_ids: Tuple[str, ...] = ()
    """Destination resources that are not migrated copies of the discovered items."""

    def count(self, state: DiffState) -> int:
        """Return how many compared items are in a state."""
        return self.state_counts.get(state, 0)

    @property
    def difference_count(self) -> int:
        """Return how many compared items are not complete."""
        return self.compared - self.count(DiffState.COMPLETE)

    @property
    def has_differences(self) -> bool:
        """Return whether any item is not complete or is inconsistent."""
        return bool(self.difference_count or self.inconsistency_count)


class UnreadableSource(_Persisted):
    """Source resources the profile has no permission to read, so they were not compared."""

    resource: str
    """Plural resource name, such as ``results``."""
    workspace: Optional[str] = None
    """Source workspace name, or None when the permission is not per workspace."""


class MigrationDiff(VersionedModel):
    """The diff of every compared resource type."""

    model_config = ConfigDict(frozen=True)

    source_hostname: str
    files: ResourceDiff = ResourceDiff()
    products: ResourceDiff = ResourceDiff()
    results: ResourceDiff = ResourceDiff()
    migration_started_at: Dict[str, AwareDatetime] = {}
    """When each migration that created compared copies started, where known."""
    unreadable_source: Tuple[UnreadableSource, ...] = ()

    @property
    def resources(self) -> Dict[str, ResourceDiff]:
        """Return each resource type's diff by its plural name."""
        return {"files": self.files, "products": self.products, "results": self.results}

    @property
    def has_differences(self) -> bool:
        """Return whether any resource is not complete or is inconsistent."""
        return any(resource.has_differences for resource in self.resources.values())

    @property
    def fully_migrated(self) -> bool:
        """Return whether everything in scope could be read and has no differences."""
        return not self.has_differences and not self.unreadable_source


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
_D = TypeVar("_D", bound=Discovered)

WorkspaceQuery = Callable[[str], Iterable[_R]]
"""Every record in one destination workspace."""


@dataclass(frozen=True)
class DestinationScan:
    """What one pass over the destination workspaces found."""

    origins: Mapping[str, int]
    migrated_copies: Mapping[str, Sequence[MigratedCopy]]
    """Migrated copies of the discovered items by source ID."""
    unmatched_count: int
    unmatched: Sequence[str]
    """IDs of the first ``MAX_SAVED_DIFFERENCES`` other destination records."""


def scan_destination(
    items: Iterable[Discovered],
    scope: DiffScope,
    query: WorkspaceQuery[_R],
    to_migrated_copy: Callable[[_R], MigratedCopy],
) -> DestinationScan:
    """Stream every record in each destination workspace once.

    Every record is counted by origin. Besides migrated copies of the items, only a
    bounded number of other record IDs are kept, since an unmigrated destination can
    hold any number of them.
    """
    source_ids = source_ids_by_destination(items, scope.destination_workspace_ids)
    origins: Counter[str] = Counter()
    migrated_copies: Dict[str, List[MigratedCopy]] = defaultdict(list)
    unmatched: List[str] = []
    unmatched_count = 0
    for workspace_id in sorted(set(scope.destination_workspace_ids.values())):
        expected = source_ids.get(workspace_id, frozenset())
        for record in query(workspace_id):
            origin = record.properties.get(SOURCE_HOSTNAME) or NOT_MIGRATED
            origins[origin] += 1
            if origin == scope.source_hostname and record.properties.get(SOURCE_ID) in expected:
                migrated_copies[source_id(record)].append(to_migrated_copy(record))
                continue
            unmatched_count += 1
            if len(unmatched) < MAX_SAVED_DIFFERENCES:
                unmatched.append(record.id)
    return DestinationScan(
        origins=dict(origins),
        migrated_copies=dict(migrated_copies),
        unmatched_count=unmatched_count,
        unmatched=unmatched,
    )


def migrated_copy(
    record: DestinationRecord,
    complete: bool = True,
    file_ids: Tuple[str, ...] = (),
    unresolved_file_ids: Tuple[str, ...] = (),
) -> MigratedCopy:
    """Return a record as a copy, recording the migration that created it and when."""
    started_at = record.properties.get(STARTED_AT)
    return MigratedCopy(
        destination_id=record.id,
        migration_id=record.properties.get(MIGRATION_ID),
        migrated_at=_parse_time(started_at) if started_at else None,
        complete=complete,
        file_ids=file_ids,
        unresolved_file_ids=unresolved_file_ids,
    )


def classify(
    items: Iterable[_D], scan: DestinationScan, name: Callable[[_D], str]
) -> List[ItemDiff]:
    """Classify each item by its migrated copies in a destination scan."""
    return [
        _item_diff(item, name(item), tuple(scan.migrated_copies.get(item.id, ()))) for item in items
    ]


def resource_diff(
    items: Sequence[ItemDiff],
    scan: DestinationScan,
    inconsistencies: Sequence[Inconsistency] = (),
) -> ResourceDiff:
    """Count classified items, keeping a bounded number of those that need attention."""
    differences = (item for item in items if item.state is not DiffState.COMPLETE)
    return ResourceDiff(
        compared=len(items),
        state_counts=dict(Counter(item.state for item in items)),
        differences=tuple(islice(differences, MAX_SAVED_DIFFERENCES)),
        inconsistency_count=len(inconsistencies),
        inconsistencies=tuple(inconsistencies[:MAX_SAVED_DIFFERENCES]),
        migrations=_migrations(items),
        destination_origins=dict(scan.origins),
        unmatched_destination_count=scan.unmatched_count,
        unmatched_destination_ids=tuple(scan.unmatched),
    )


def _migrations(items: Iterable[ItemDiff]) -> Dict[str, MigrationCopies]:
    counts: Counter[str] = Counter()
    started: Dict[str, datetime] = {}
    for item in items:
        for copy in item.migrated_copies:
            migration = copy.migration_id or UNKNOWN_MIGRATION
            counts[migration] += 1
            if copy.migrated_at and (
                migration not in started or copy.migrated_at < started[migration]
            ):
                started[migration] = copy.migrated_at
    return {
        migration: MigrationCopies(copies=count, started_at=started.get(migration))
        for migration, count in counts.items()
    }


def _parse_time(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _item_diff(item: Discovered, name: str, migrated_copies: Tuple[MigratedCopy, ...]) -> ItemDiff:
    return ItemDiff(
        source_id=item.id,
        name=name,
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
