"""Human-readable summary of a migration diff, leading with what needs attention."""

from collections import Counter
from pathlib import Path
from typing import Callable, Dict, List

from slcli.migration.diff import Check, DiffState, ItemDiff, MigrationDiff, ResourceDiff
from slcli.migration.summary import MAX_LISTED_ITEMS

ResourceCount = Callable[[ResourceDiff], int]

_SINGULAR = {"Files": "file", "Products": "product", "Results": "result"}
_CHECKS: Dict[Check, str] = {
    "steps": "step count differs",
    "linked-files-missing": "linked files missing in destination",
    "source-files-unlinked": "files not linked",
}


def format_diff(diff: MigrationDiff, path: Path, detail: bool) -> str:
    """Return whether the source is fully migrated, then any differences.

    Only nonzero counts are shown. Differences are listed up to a limit unless
    ``detail`` is set, which also lists resources only in the destination.
    Everything is in the saved diff at ``path``.
    """
    differences = [
        line for name, resource in diff.resources.items() for line in _format_differences(name, resource)
    ]
    listed = differences if detail else differences[:MAX_LISTED_ITEMS]
    more = len(differences) - len(listed)
    destination_only = [
        f"  {name}/{destination_id}"
        for name, resource in diff.resources.items()
        for destination_id in resource.unmatched_destination_ids
    ]
    return "\n".join(
        [
            f"Compared {_format_resource_counts(diff, lambda r: len(r.items), keep_zero=True)} "
            f"from {diff.source_hostname}.",
            *([] if diff.has_differences else ["\u2705 No differences. Source fully migrated."]),
            *_finding(diff, "Only in source", _state_count(DiffState.MISSING)),
            *_finding(diff, "Partially migrated", _state_count(DiffState.INCOMPLETE)),
            *_finding(diff, "Migrated more than once", _state_count(DiffState.CONFLICTING)),
            *_finding(diff, "Differs from source", lambda r: len(r.inconsistencies)),
            *_describe_migration_history(diff),
            *(["Differences:", *listed] if listed else []),
            *([f"  +{more} more (use --detail)"] if more else []),
            *(
                ["The destination also contains resources that are not in the source."]
                if destination_only
                else []
            ),
            *(["Only in destination:", *destination_only] if detail and destination_only else []),
            f"Details: {path}",
        ]
    )


def _state_count(state: DiffState) -> ResourceCount:
    return lambda resource: sum(1 for item in resource.items if item.state is state)


def _format_resource_counts(diff: MigrationDiff, count: ResourceCount, keep_zero: bool = False) -> str:
    counts = ((name, count(resource)) for name, resource in diff.resources.items())
    return ", ".join(
        f"{value} {_SINGULAR[name] if value == 1 else name.lower()}"
        for name, value in counts
        if value or keep_zero
    )


def _finding(diff: MigrationDiff, title: str, count: ResourceCount) -> List[str]:
    counts = _format_resource_counts(diff, count)
    return [f"{title}: {counts}"] if counts else []


def _describe_migration_history(diff: MigrationDiff) -> List[str]:
    """Name the migrations that created destination copies, when there was more than one."""
    migrations = Counter(
        copy.migration_id or "unknown"
        for resource in diff.resources.values()
        for item in resource.items
        for copy in item.migrated_copies
    )
    if len(migrations) < 2:
        return []
    return [
        f"Destination copies come from {len(migrations)} migrations:",
        *(f"  {migration}: {count}" for migration, count in sorted(migrations.items())),
    ]


def _format_diff_state(item: ItemDiff) -> str:
    copies = ", ".join(copy.destination_id for copy in item.migrated_copies)
    return {
        DiffState.MISSING: "only in source",
        DiffState.INCOMPLETE: f"partially migrated to {copies}",
        DiffState.CONFLICTING: f"migrated {len(item.migrated_copies)} times: {copies}",
    }[item.state]


def _format_differences(name: str, resource: ResourceDiff) -> List[str]:
    return [
        *(
            f"  {name}/{item.source_id} ({item.workspace}): {_format_diff_state(item)}"
            for item in resource.differences
        ),
        *(
            f"  {name}/{issue.source_id} -> {issue.destination_id}: "
            f"{_CHECKS[issue.check]}: {issue.detail}"
            for issue in resource.inconsistencies
        ),
    ]
