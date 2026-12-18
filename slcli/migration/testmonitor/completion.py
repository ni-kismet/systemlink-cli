"""Mark migrated test results complete once every migration step has succeeded."""

from datetime import datetime, timezone
from typing import List, Sequence

from slcli.migration.annotations import COMPLETE, COMPLETED_AT, STATUS
from slcli.migration.testmonitor.migration import size_bounded_chunks
from slcli.migration.testmonitor.models import TestMonitorMigration
from slcli.migration.testmonitor.writer import DestinationWriter, Record


def _update_results(writer: DestinationWriter, updates: Sequence[Record], *, replace: bool) -> None:
    response = writer.update_results(updates, replace=replace)
    expected = {record["id"] for record in updates}
    returned = {record.get("id") for record in response.created}
    if response.failed or response.error or not expected.issubset(returned):
        raise ValueError(f"Failed to update results: {', '.join(sorted(expected))}")


def complete_results(writer: DestinationWriter, migration: TestMonitorMigration) -> None:
    """Mark migrated results COMPLETE.

    Partial result migrations remain incomplete. Updates merge only completion
    properties, preserving unresolved-file annotations and all other fields.

    Raises:
        ValueError: If any completion update is rejected or not acknowledged.
    """
    result_ids = [item.destination_id for batch in migration.results for item in batch.migrated]
    for updates in size_bounded_chunks(_completion_updates(result_ids), lambda update: update):
        _update_results(writer, updates, replace=False)


def _completion_updates(result_ids: Sequence[str]) -> List[Record]:
    completed_at = datetime.now(timezone.utc).isoformat()
    return [
        {"id": result_id, "properties": {STATUS: COMPLETE, COMPLETED_AT: completed_at}}
        for result_id in result_ids
    ]
