"""CLI registration for the ``migrate`` command group.

Migration depends on the optional ``migration`` extra, so this module imports
``slcli.migration`` only when the command runs.
"""

from importlib.util import find_spec
from types import ModuleType
from typing import Any, Callable, Dict, List, Optional, TypeVar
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


_F = TypeVar("_F", bound=Callable[..., Any])


def _command_module() -> ModuleType:
    """Import the migration package, which needs the optional ``migration`` extra."""
    try:
        from slcli.migration import command
    except ModuleNotFoundError as exc:
        if (exc.name or "").partition(".")[0] not in _MIGRATION_EXTRA_PACKAGES:
            raise
        raise click.ClickException(
            "Migration dependencies are not installed. Install systemlink-cli with "
            "the 'migration' extra, for example: pipx install 'systemlink-cli[migration]'."
        ) from exc
    return command


def _migration_input_options(func: _F) -> _F:
    """Add the profile, mapping, and batch options that a new migration saves.

    Only ``run`` and ``plan`` take them; ``apply`` and ``resume`` reuse the saved values.
    """
    for option in reversed(
        (
            click.option(
                "--source-profile", required=True, help="Named source SystemLink profile."
            ),
            click.option(
                "--destination-profile",
                required=True,
                help="Named destination SystemLink profile.",
            ),
            click.option(
                "--workspace-mappings",
                callback=_parse_workspace_mappings,
                help=(
                    "Comma-delimited SOURCE or SOURCE:DESTINATION workspace mappings. "
                    "Escape ',' or ':' in a workspace name with a backslash, for example "
                    "Lab\\:A:Dest. Only the listed source workspaces are migrated; all when "
                    "omitted. Missing destination workspaces are created unless the "
                    "destination profile is readonly."
                ),
            ),
            click.option(
                "--product-batch-size", type=click.IntRange(min=1), default=None, hidden=True
            ),
            click.option(
                "--result-batch-size", type=click.IntRange(min=1), default=None, hidden=True
            ),
        )
    ):
        func = option(func)
    return func


_migration_id_option = click.option(
    "--migration-id", required=True, help="ID of an existing migration, printed when it started."
)
_prefect_api_url_option = click.option(
    "--prefect-api-url",
    callback=_validate_prefect_api_url,
    help="Use an externally managed Prefect server instead of starting one.",
)


def _batch_sizes(
    product_batch_size: Optional[int], result_batch_size: Optional[int]
) -> Dict[str, int]:
    return {
        key: value
        for key, value in (
            ("product_batch_size", product_batch_size),
            ("result_batch_size", result_batch_size),
        )
        if value is not None
    }


def register_migrate_command(cli: click.Group) -> None:
    """Register the migrate command group, hidden without the migration extra."""

    @cli.group(name="migrate", hidden=not migration_extra_installed())
    def migrate() -> None:
        """Migrate resources from a SystemLink Server to another SystemLink.

        Use 'run' to plan and apply in one step, or 'plan' then 'apply' to review
        discovery before writing to the destination. Resume an interrupted run with
        'resume'. Test results use mapped file IDs. Unresolved source IDs are omitted
        and recorded in the Migration.UnresolvedFileIds property. Results stay
        INCOMPLETE until Test Monitor migration succeeds.
        """

    @migrate.command(name="run")
    @_migration_input_options
    @_prefect_api_url_option
    def run_command(
        source_profile: str,
        destination_profile: str,
        workspace_mappings: Optional[Dict[str, str]],
        product_batch_size: Optional[int],
        result_batch_size: Optional[int],
        prefect_api_url: Optional[str],
    ) -> None:
        """Plan and apply a new migration in one step."""
        _command_module().start_migration(
            source_profile,
            destination_profile,
            workspace_mappings,
            prefect_api_url,
            **_batch_sizes(product_batch_size, result_batch_size),
        )

    @migrate.command(name="plan")
    @_migration_input_options
    @_prefect_api_url_option
    def plan_command(
        source_profile: str,
        destination_profile: str,
        workspace_mappings: Optional[Dict[str, str]],
        product_batch_size: Optional[int],
        result_batch_size: Optional[int],
        prefect_api_url: Optional[str],
    ) -> None:
        """Discover source resources and save a plan without changing the destination."""
        _command_module().plan_migration(
            source_profile,
            destination_profile,
            workspace_mappings,
            prefect_api_url,
            **_batch_sizes(product_batch_size, result_batch_size),
        )

    @migrate.command(name="apply")
    @_migration_id_option
    @_prefect_api_url_option
    def apply_command(migration_id: str, prefect_api_url: Optional[str]) -> None:
        """Apply a saved plan using its profiles and mappings; never rediscovers the source."""
        _command_module().apply_migration(migration_id, prefect_api_url)

    @migrate.command(name="resume")
    @_migration_id_option
    @_prefect_api_url_option
    def resume_command(migration_id: str, prefect_api_url: Optional[str]) -> None:
        """Finish an interrupted run, reusing completed work.

        A run started by 'plan' and not yet applied stops after saving its plan.
        Other runs finish discovery if needed, then apply.
        """
        _command_module().resume_migration(migration_id, prefect_api_url)
