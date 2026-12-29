"""Tests for planning discovered files against the destination."""

import itertools
import re
from datetime import datetime, timezone
from typing import Iterable, List, Optional, Sequence, Set

import pytest

from slcli.migration.annotations import MIGRATION_ID, SOURCE_ID
from slcli.migration.files.client import SourceFile
from slcli.migration.files.models import DiscoveredFile, FileDiscovery
from slcli.migration.files.planning import plan_files
from slcli.migration.global_reconciliation import ReconciliationScope

SCOPE = ReconciliationScope(
    migration_id="this",
    source_hostname="source.example",
    destination_workspace_ids={"Lab": "lab-dest"},
)
EARLIER = datetime(2025, 1, 1, tzinfo=timezone.utc)
LATER = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FakeDestination:
    """Destination files migrated earlier, plus the IDs already in use."""

    def __init__(
        self, migrated: Sequence[SourceFile] = (), existing: Optional[Iterable[str]] = None
    ) -> None:
        """Store migrated files and in-use IDs; migrated file IDs are in use."""
        self._migrated = list(migrated)
        self._existing = set(existing or ()) | {file.id for file in migrated}

    def query_files_migrated_from(
        self, source_hostname: str, workspace_id: str
    ) -> List[SourceFile]:
        return self._migrated if workspace_id == "lab-dest" else []

    def query_generated_ids_in_use(self, ids: Sequence[str]) -> Set[str]:
        return set(ids) & self._existing


class AlwaysConflicting(FakeDestination):
    """Reports every queried ID as already in use."""

    def query_generated_ids_in_use(self, ids: Sequence[str]) -> Set[str]:
        return set(ids)


def _discovery(*file_ids: str) -> FileDiscovery:
    return FileDiscovery(
        files=tuple(DiscoveredFile(id=file_id, workspace="Lab") for file_id in file_ids),
        workspaces=("Lab",),
    )


def _migrated(source_id: str, destination_id: str, created: datetime = EARLIER) -> SourceFile:
    return SourceFile(
        id=destination_id,
        created=created,
        properties={SOURCE_ID: source_id, MIGRATION_ID: "earlier"},
    )


@pytest.fixture
def candidate_ids(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Make pre-allocation draw these IDs in order."""
    candidates: List[str] = []
    monkeypatch.setattr(
        "slcli.migration.files.planning.secrets.token_hex",
        lambda _nbytes: candidates.pop(0),
    )
    return candidates


def test_previously_migrated_files_keep_their_newest_destination_id(
    candidate_ids: List[str],
) -> None:
    candidate_ids.append("ab" * 12)
    destination = FakeDestination(
        [_migrated("old", "older-copy"), _migrated("old", "newer-copy", created=LATER)]
    )

    plan = plan_files(destination, _discovery("old", "new"), SCOPE)

    assert plan == FileDiscovery(
        files=(DiscoveredFile(id="new", workspace="Lab"),),
        previously_migrated=(DiscoveredFile(id="old", workspace="Lab"),),
        source_to_destination_id_map={"old": "newer-copy", "new": "ab" * 12},
        workspaces=("Lab",),
    )


def test_every_file_to_migrate_maps_to_a_unique_objectid_shaped_id() -> None:
    plan = plan_files(FakeDestination(), _discovery("f1", "f2", "f3"), SCOPE)

    new_ids = plan.source_to_destination_id_map.values()
    assert set(plan.source_to_destination_id_map) == {"f1", "f2", "f3"}
    assert len(set(new_ids)) == 3
    assert all(re.fullmatch(r"[0-9a-f]{24}", new_id) for new_id in new_ids)


def test_allocation_regenerates_a_candidate_equal_to_a_source_id(
    candidate_ids: List[str],
) -> None:
    candidate_ids.extend(["f1", "ab" * 12])

    plan = plan_files(FakeDestination(), _discovery("f1"), SCOPE)

    assert plan.source_to_destination_id_map == {"f1": "ab" * 12}


def test_allocation_regenerates_an_id_already_on_the_destination(
    candidate_ids: List[str],
) -> None:
    candidate_ids.extend(["aa" * 12, "bb" * 12])

    plan = plan_files(FakeDestination(existing={"aa" * 12}), _discovery("f1"), SCOPE)

    assert plan.source_to_destination_id_map == {"f1": "bb" * 12}


def test_planning_fails_when_the_destination_always_reports_conflicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counter = itertools.count(1)
    monkeypatch.setattr(
        "slcli.migration.files.planning.secrets.token_hex",
        lambda _nbytes: f"{next(counter):024x}",
    )

    with pytest.raises(ValueError, match="unused on the destination"):
        plan_files(AlwaysConflicting(), _discovery("f1"), SCOPE)


def test_planned_files_survive_a_json_round_trip() -> None:
    destination = FakeDestination([_migrated("old", "existing")])
    plan = plan_files(destination, _discovery("old", "new"), SCOPE)

    assert FileDiscovery.model_validate_json(plan.model_dump_json()) == plan
