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

    ``run`` and ``plan`` reuse saved inputs when ``--migration-id`` is supplied.
    """
    for option in reversed(
        (
            click.option(
                "--source-profile",
                help="Named source SystemLink profile (required without --migration-id).",
            ),
            click.option(
                "--destination-profile",
                help="Named destination SystemLink profile (required without --migration-id).",
            ),
            click.option(
                "--migration-id",
                help="Continue an existing migration using its saved inputs.",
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


def _param_name_to_option_name(name: str) -> str:
    return "--" + name.replace("_", "-")


def _validate_migration_inputs(ctx: click.Context) -> None:
    inputs = (
        "source_profile",
        "destination_profile",
        "workspace_mappings",
        "product_batch_size",
        "result_batch_size",
    )
    if ctx.params["migration_id"] is not None:
        for name in inputs:
            if ctx.params[name] is not None:
                option = _param_name_to_option_name(name)
                raise click.UsageError(f"{option} cannot be used with --migration-id.")
    else:
        for name in ("source_profile", "destination_profile"):
            if ctx.params[name] is None:
                option = _param_name_to_option_name(name)
                raise click.UsageError(f"Missing option '{option}'.")


_migration_id_option = click.option(
    "--migration-id", required=True, help="ID of an existing migration, printed when it started."
)
_prefect_api_url_option = click.option(
    "--prefect-api-url",
    callback=_validate_prefect_api_url,
    hidden=True,
    help=(
        "Development and test use only: trust an externally managed Prefect server "
        "instead of starting one whose ownership slcli verifies."
    ),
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

        Use 'run' to plan and apply, or 'plan' then 'apply' to review discovery
        before writing. Pass --migration-id to 'run' or 'plan' to continue saved work.
        Press Ctrl+C to request shutdown; press it twice to force shutdown.

        Test results use mapped file IDs. Unresolved source IDs are omitted and
        recorded in Migration.UnresolvedFileIds. Results stay INCOMPLETE until
        Test Monitor migration succeeds. Feeds and their packages are planned
        against destination constraints; the summary lists included feeds,
        excluded feeds with reasons, and renamed feeds.
        """

    @migrate.command(name="run")
    @_migration_input_options
    @_prefect_api_url_option
    @click.pass_context
    def run_command(
        ctx: click.Context,
        source_profile: Optional[str],
        destination_profile: Optional[str],
        migration_id: Optional[str],
        workspace_mappings: Optional[Dict[str, str]],
        product_batch_size: Optional[int],
        result_batch_size: Optional[int],
        prefect_api_url: Optional[str],
    ) -> None:
        """Plan and apply a migration.

        With --migration-id, reuse saved inputs and any completed plan.
        Finish planning if needed, then apply, reusing completed tasks.
        """
        _validate_migration_inputs(ctx)
        if migration_id is not None:
            _command_module().continue_migration(migration_id, prefect_api_url)
            return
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
    @click.pass_context
    def plan_command(
        ctx: click.Context,
        source_profile: Optional[str],
        destination_profile: Optional[str],
        migration_id: Optional[str],
        workspace_mappings: Optional[Dict[str, str]],
        product_batch_size: Optional[int],
        result_batch_size: Optional[int],
        prefect_api_url: Optional[str],
    ) -> None:
        """Save a plan without changing the destination.

        With --migration-id, finish planning or reuse the completed plan.
        A completed plan is never refreshed. This does not continue or undo
        an earlier apply.
        """
        _validate_migration_inputs(ctx)
        if migration_id is not None:
            _command_module().continue_plan(migration_id, prefect_api_url)
            return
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

    @migrate.command(name="diff")
    @click.option("--source-profile", required=True, help="Named source SystemLink profile.")
    @click.option(
        "--destination-profile", required=True, help="Named destination SystemLink profile."
    )
    @click.option(
        "--workspace-mappings",
        callback=_parse_workspace_mappings,
        help=(
            "Comma-delimited SOURCE or SOURCE:DESTINATION workspace mappings, as given to "
            "'run' or 'plan'. Only the listed source workspaces are compared; all when omitted."
        ),
    )
    @click.option(
        "--detail",
        is_flag=True,
        help=(
            "List every saved difference with its IDs, and resources only in the destination. "
            "Up to 1000 of each kind are saved."
        ),
    )
    @_prefect_api_url_option
    def diff_command(
        source_profile: str,
        destination_profile: str,
        workspace_mappings: Optional[Dict[str, str]],
        detail: bool,
        prefect_api_url: Optional[str],
    ) -> None:
        """Compare the source with what migrations wrote, changing neither server.

        Discovers the source afresh and matches each file, product, and result
        with destination copies that any migration from the same source created.
        Resources are complete, missing, incomplete, or conflicting (more than
        one copy). Complete results are also checked for matching step counts
        and file links. Exits with status 1 when there are differences or the
        source profile lacks permission to read resources in scope.
        """
        _command_module().diff_migration(
            source_profile, destination_profile, workspace_mappings, prefect_api_url, detail
        )
