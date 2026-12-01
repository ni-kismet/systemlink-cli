"""CLI registration for the ``migrate`` command.

Migration depends on the optional ``migration`` extra, so this module imports
``slcli.migration`` only when the command runs.
"""

from importlib.util import find_spec
from typing import Dict, List, Optional
from urllib.parse import urlparse

import click

_MIGRATION_EXTRA_PACKAGES = frozenset({"prefect", "psutil", "pydantic"})


def migration_extra_installed() -> bool:
    """Return whether the ``migration`` extra's packages are installed, without importing them."""
    return all(find_spec(package) is not None for package in _MIGRATION_EXTRA_PACKAGES)


_MAPPING_FORMAT_ERROR = "workspace mappings must be SOURCE or SOURCE:DESTINATION"


def _split_workspace_mappings(value: str) -> List[List[str]]:
    r"""Split mappings on unescaped commas and colons.

    A backslash makes the next character literal, so \, and \: allow workspace
    names containing a comma or colon. SystemLink workspace names cannot contain
    backslashes or leading/trailing spaces, so escaping is unambiguous and
    surrounding whitespace is ignored.
    """
    items: List[List[str]] = [[]]
    part: List[str] = []

    def finish_part() -> None:
        items[-1].append("".join(part).strip())
        part.clear()

    chars = iter(value)
    for char in chars:
        if char == "\\":
            escaped = next(chars, None)
            if escaped is None:
                raise click.BadParameter("workspace mappings cannot end with an escape '\\'")
            part.append(escaped)
        elif char == ":":
            finish_part()
        elif char == ",":
            finish_part()
            items.append([])
        else:
            part.append(char)
    finish_part()
    return items


def _parse_workspace_mappings(
    ctx: click.Context, param: click.Parameter, value: Optional[str]
) -> Optional[Dict[str, str]]:
    """Parse comma-delimited SOURCE or SOURCE:DESTINATION workspace mappings."""
    if value is None:
        return None
    mappings: Dict[str, str] = {}
    for parts in _split_workspace_mappings(value):
        if len(parts) > 2 or not all(parts):
            raise click.BadParameter(_MAPPING_FORMAT_ERROR)
        source, destination = parts[0], parts[-1]
        if source in mappings:
            raise click.BadParameter(f"workspace '{source}' is mapped more than once")
        mappings[source] = destination
    return mappings


def _validate_prefect_api_url(
    ctx: click.Context, param: click.Parameter, value: Optional[str]
) -> Optional[str]:
    if value is not None:
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise click.BadParameter("must be an HTTP or HTTPS URL")
    return value


def register_migrate_command(cli: click.Group) -> None:
    """Register the migrate command, hidden without the migration extra."""

    @cli.command(name="migrate", hidden=not migration_extra_installed())
    @click.option("--source-profile", help="Named source SystemLink profile for a new migration.")
    @click.option(
        "--destination-profile",
        help="Named destination SystemLink profile for a new migration.",
    )
    @click.option(
        "--workspace-mappings",
        callback=_parse_workspace_mappings,
        help=(
            "Comma-delimited SOURCE or SOURCE:DESTINATION workspace mappings. "
            "Escape ',' or ':' in a workspace name with a backslash, for example Lab\\:A:Dest. "
            "Only the listed source workspaces are migrated; all when omitted. "
            "Missing destination workspaces are created unless the destination profile is readonly."
        ),
    )
    @click.option(
        "--migration-id",
        help="Resume an existing migration, retrying only unfinished work.",
    )
    @click.option("--product-batch-size", type=click.IntRange(min=1), default=None, hidden=True)
    @click.option("--result-batch-size", type=click.IntRange(min=1), default=None, hidden=True)
    @click.option(
        "--prefect-api-url",
        callback=_validate_prefect_api_url,
        help="Use an externally managed Prefect server instead of starting one.",
    )
    def migrate(
        source_profile: Optional[str],
        destination_profile: Optional[str],
        workspace_mappings: Optional[Dict[str, str]],
        migration_id: Optional[str],
        product_batch_size: Optional[int],
        result_batch_size: Optional[int],
        prefect_api_url: Optional[str],
    ) -> None:
        """Discover and migrate resources from a SystemLink Server.

        Test results use mapped file IDs. Unresolved source IDs are omitted and
        recorded in the Migration.UnresolvedFileIds property. Results stay
        INCOMPLETE until Test Monitor migration succeeds. Feeds and their packages
        are discovered and planned against destination constraints; the summary
        lists included feeds, excluded feeds with reasons, and renamed feeds.
        """
        new_run_options = (
            source_profile,
            destination_profile,
            workspace_mappings,
            product_batch_size,
            result_batch_size,
        )
        if migration_id is not None and any(value is not None for value in new_run_options):
            raise click.UsageError(
                "--migration-id cannot be combined with --source-profile, "
                "--destination-profile, --workspace-mappings, or batch sizes"
            )
        if migration_id is None and (source_profile is None or destination_profile is None):
            raise click.UsageError(
                "Provide --source-profile and --destination-profile for a new migration "
                "or --migration-id for an existing one"
            )

        try:
            from slcli.migration import command
        except ModuleNotFoundError as exc:
            if (exc.name or "").partition(".")[0] not in _MIGRATION_EXTRA_PACKAGES:
                raise
            raise click.ClickException(
                "Migration dependencies are not installed. Install systemlink-cli with "
                "the 'migration' extra, for example: pipx install 'systemlink-cli[migration]'."
            ) from exc

        if migration_id is not None:
            command.resume_migration(migration_id, prefect_api_url)
        elif source_profile is not None and destination_profile is not None:
            batch_sizes = {
                key: value
                for key, value in (
                    ("product_batch_size", product_batch_size),
                    ("result_batch_size", result_batch_size),
                )
                if value is not None
            }
            command.start_migration(
                source_profile,
                destination_profile,
                workspace_mappings,
                prefect_api_url,
                **batch_sizes,
            )
