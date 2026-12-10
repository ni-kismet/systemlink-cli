"""Tests for global reconciliation against earlier migrations."""

from typing import Dict, List

from slcli.migration.annotations import MIGRATION_ID, SOURCE_ID
from slcli.migration.global_reconciliation import ReconciliationScope, previously_migrated, split
from slcli.migration.testmonitor.client import Product
from slcli.migration.testmonitor.models import DiscoveredProduct

SCOPE = ReconciliationScope(
    migration_id="this",
    source_hostname="source.example",
    destination_workspace_ids={"Lab": "lab-dest"},
)


def _migrated(source_id: str, destination_id: str, migration_id: str = "earlier") -> Product:
    return Product(
        id=destination_id,
        part_number="PN",
        properties={SOURCE_ID: source_id, MIGRATION_ID: migration_id},
    )


class FakeDestination:
    """Serves migrated records per destination workspace and records each query."""

    def __init__(self, records: Dict[str, List[Product]]) -> None:
        """Store records by destination workspace ID."""
        self.records = records
        self.queries: List[tuple[str, str]] = []

    def query(self, source_hostname: str, workspace_id: str) -> List[Product]:
        self.queries.append((source_hostname, workspace_id))
        return self.records.get(workspace_id, [])


def test_previously_migrated_matches_other_migrations_of_the_discovered_items() -> None:
    destination = FakeDestination(
        {
            "lab-dest": [
                _migrated("a", "earlier-a"),
                _migrated("b", "this-b", migration_id="this"),
                _migrated("not-discovered", "earlier-other"),
            ]
        }
    )
    items = [DiscoveredProduct(id=item, workspace="Lab") for item in ("a", "b")]

    records = list(previously_migrated(items, SCOPE, destination.query))

    assert [record.id for record in records] == ["earlier-a"]


def test_previously_migrated_queries_each_existing_destination_workspace_once() -> None:
    destination = FakeDestination(
        {"lab-dest": [_migrated("a", "earlier-a"), _migrated("c", "earlier-c")]}
    )
    merged = ReconciliationScope(
        migration_id="this",
        source_hostname="source.example",
        destination_workspace_ids={"Lab": "lab-dest", "OtherLab": "lab-dest"},
    )
    items = [
        DiscoveredProduct(id="a", workspace="Lab"),
        DiscoveredProduct(id="b", workspace="Lab"),
        DiscoveredProduct(id="c", workspace="OtherLab"),
        DiscoveredProduct(id="d", workspace="NotOnDestination"),
    ]

    records = list(previously_migrated(items, merged, destination.query))

    assert (destination.queries, [record.id for record in records]) == (
        [("source.example", "lab-dest")],
        ["earlier-a", "earlier-c"],
    )


def test_split_separates_previously_migrated_items_in_order() -> None:
    a, b, c = (DiscoveredProduct(id=item, workspace="Lab") for item in ("a", "b", "c"))

    assert split([a, b, c], {"b"}) == ((a, c), (b,))
