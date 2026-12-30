"""Human-readable summary of a migration diff, leading with what needs attention.

Resources are named for people: files by name, products by part number, and results by
program, part number, and start time. IDs appear only with ``detail``.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from slcli.migration.diff import (
    DiffState,
    Inconsistency,
    ItemDiff,
    MigrationDiff,
    ResourceDiff,
)
from slcli.migration.summary import MAX_LISTED_ITEMS

ResourceCount = Callable[[ResourceDiff], int]

_SINGULAR = {"files": "file", "products": "product", "results": "result"}
_HEADINGS = {
    "files": "Files",
    "products": "Test Monitor products",
    "results": "Test Monitor results",
}
_OK = "\u2705"
_FAILED = "\u274c"


def format_diff(diff: MigrationDiff, path: Path, detail: bool) -> str:
    """Return whether the source is fully migrated, then any differences.

    Differences are listed up to a limit unless ``detail`` is set, which lists every
    saved difference with its IDs, and the resources only in the destination.
    Everything that was kept is in the saved diff at ``path``.
    """
    groups = [
        (_HEADINGS[name], _format_differences(resource, detail))
        for name, resource in diff.resources.items()
    ]
    differences = _listed(groups, None if detail else MAX_LISTED_ITEMS)
    destination_only = _format_resource_counts(diff, lambda r: r.unmatched_destination_count)
    return "\n".join(
        [
            "",
            _headline(diff),
            *_format_unreadable_source(diff),
            f"Compared {_format_resource_counts(diff, lambda r: r.compared)} "
            f"from {diff.source_hostname}.",
            *_finding(diff, "Only in source", _state_count(DiffState.MISSING)),
            *_finding(diff, "Partially migrated", _state_count(DiffState.INCOMPLETE)),
            *_finding(diff, "Migrated more than once", _state_count(DiffState.CONFLICTING)),
            *_finding(
                diff,
                "Differs from source",
                lambda r: len({issue.source_id for issue in r.inconsistencies}),
            ),
            *_describe_migration_history(diff),
            *(["Differences:", *differences] if differences else []),
            *(
                [f"The destination also contains {destination_only} that are not in the source."]
                if _total(diff, lambda r: r.unmatched_destination_count)
                else []
            ),
            *(_format_destination_only(diff) if detail else []),
            f"Details: {path}",
        ]
    )


def _headline(diff: MigrationDiff) -> str:
    if diff.fully_migrated:
        return f"{_OK} No differences. Source fully migrated."
    if diff.has_differences:
        return f"{_FAILED} Source is not fully migrated."
    return f"{_FAILED} Diff failed: some source resources could not be read."


def _format_unreadable_source(diff: MigrationDiff) -> List[str]:
    if not diff.unreadable_source:
        return []
    return [
        "Not compared, because the source profile has no permission to read them:",
        *(
            f"  {item.resource}" + (f" in {item.workspace}" if item.workspace else "")
            for item in diff.unreadable_source
        ),
    ]


def _listed(groups: List[Tuple[str, List[str]]], limit: Optional[int]) -> List[str]:
    """Return grouped lines under their headings, up to ``limit`` item lines."""
    lines: List[str] = []
    remaining = limit
    hidden = 0
    for heading, items in groups:
        shown = items if remaining is None else items[:remaining]
        hidden += len(items) - len(shown)
        if shown:
            lines.extend([f"  {heading}:", *(f"    {item}" for item in shown)])
        if remaining is not None:
            remaining -= len(shown)
    return [*lines, *([f"  +{hidden} more (use --detail)"] if hidden else [])]


def _state_count(state: DiffState) -> ResourceCount:
    return lambda resource: resource.count(state)


def _total(diff: MigrationDiff, count: ResourceCount) -> int:
    return sum(count(resource) for resource in diff.resources.values())


def _plural(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def _format_resource_counts(diff: MigrationDiff, count: ResourceCount) -> str:
    """Return ``57 resources (32 files, 0 products, 25 results)``."""
    parts = ", ".join(
        _plural(count(resource), _SINGULAR[name], name) for name, resource in diff.resources.items()
    )
    return f"{_plural(_total(diff, count), 'resource', 'resources')} ({parts})"


def _finding(diff: MigrationDiff, title: str, count: ResourceCount) -> List[str]:
    return [f"{title}: {_format_resource_counts(diff, count)}"] if _total(diff, count) else []


def _describe_migration_history(diff: MigrationDiff) -> List[str]:
    """Name the migrations that created the compared destination copies, oldest first."""
    migrations = {
        migration for resource in diff.resources.values() for migration in resource.migrations
    }
    if not migrations:
        return []

    def started(migration: str) -> Optional[datetime]:
        return diff.migration_started_at.get(migration)

    ordered = sorted(
        migrations,
        key=lambda m: (
            started(m) is None,
            started(m) or datetime.min.replace(tzinfo=timezone.utc),
            m,
        ),
    )
    return [
        f"Destination copies come from {_plural(len(migrations), 'migration', 'migrations')}:",
        *(
            f"  {_format_time(started(migration))} ({migration}): "
            f"{_format_resource_counts(diff, _copies_of(migration))}"
            for migration in ordered
        ),
    ]


def _copies_of(migration: str) -> ResourceCount:
    return lambda resource: (
        resource.migrations[migration].copies if migration in resource.migrations else 0
    )


def _format_time(value: Optional[datetime]) -> str:
    if value is None:
        return "Unknown time"
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _format_diff_state(item: ItemDiff) -> str:
    return {
        DiffState.MISSING: "only in source",
        DiffState.INCOMPLETE: "partially migrated",
        DiffState.CONFLICTING: f"migrated {len(item.migrated_copies)} times",
    }[item.state]


def _format_check(issue: Inconsistency) -> str:
    files = len(issue.file_ids)
    return {
        "steps": f"step count differs ({issue.detail})",
        "linked-files-missing": f"{_plural(files, 'linked file', 'linked files')} "
        "missing in destination",
        "source-files-unlinked": f"{_plural(files, 'source file', 'source files')} not linked",
    }[issue.check]


def _format_differences(resource: ResourceDiff, detail: bool) -> List[str]:
    lines = [
        *(
            f"{item.name} ({item.workspace}): {_format_diff_state(item)}"
            + (
                _format_ids(item.source_id, *(c.destination_id for c in item.migrated_copies))
                if detail
                else ""
            )
            for item in resource.differences
        ),
        *(
            f"{issue.name}: {_format_check(issue)}"
            + (
                _format_ids(issue.source_id, issue.destination_id, files=issue.file_ids)
                if detail
                else ""
            )
            for issue in resource.inconsistencies
        ),
    ]
    unsaved = (
        resource.difference_count
        - len(resource.differences)
        + resource.inconsistency_count
        - len(resource.inconsistencies)
    )
    if detail and unsaved:
        lines.append(f"+{unsaved} more not saved")
    return lines


def _format_ids(source_id: str, *destination_ids: str, files: Tuple[str, ...] = ()) -> str:
    parts = [f"source {source_id}"]
    if destination_ids:
        parts.append(f"destination {', '.join(destination_ids)}")
    if files:
        parts.append(f"files {', '.join(files)}")
    return f" [{'; '.join(parts)}]"


def _format_destination_only(diff: MigrationDiff) -> List[str]:
    groups: Dict[str, List[str]] = {}
    for name, resource in diff.resources.items():
        ids = list(resource.unmatched_destination_ids)
        unsaved = resource.unmatched_destination_count - len(ids)
        if unsaved:
            ids.append(f"+{unsaved} more not saved")
        if ids:
            groups[_HEADINGS[name]] = ids
    if not groups:
        return []
    return [
        "Only in destination:",
        *(
            line
            for heading, ids in groups.items()
            for line in (f"  {heading}:", *(f"    {value}" for value in ids))
        ),
    ]
