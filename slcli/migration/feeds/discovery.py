"""Source-only discovery of SLS feeds and their package metadata."""

import logging
from typing import Iterable, List, Mapping, Protocol

from slcli.migration.feeds.client import SourceFeed, SourcePackage
from slcli.migration.feeds.models import (
    DiscoveredFeed,
    DiscoveredPackage,
    FeedDiscovery,
    FeedExclusionReason,
)
from slcli.migration.progress import discovery_activity, discovery_found

_logger = logging.getLogger(__name__)


class FeedSource(Protocol):
    """SLS feed queries required by discovery."""

    def list_feeds(self) -> Iterable[SourceFeed]:
        """Return every readable feed."""
        ...

    def list_packages(self, feed_id: str) -> Iterable[SourcePackage]:
        """Return every package in one feed."""
        ...


def _package(package: SourcePackage) -> DiscoveredPackage:
    return DiscoveredPackage(
        id=package.id,
        file_name=package.metadata.file_name,
        download_path=package.file_uri,
        size_bytes=package.metadata.size,
        md5=package.md5,
    )


def discover_feeds(
    client: FeedSource,
    selected_workspaces: Mapping[str, str],
    workspace_mappings: Mapping[str, str],
) -> FeedDiscovery:
    """Discover the feeds in the selected source workspaces and their packages.

    Feeds outside the selected workspaces are only counted. A feed in a selected
    workspace without a destination mapping is recorded as excluded, without
    listing its packages. Every other feed is included with its source values
    unchanged; planning validates them. Any listing error propagates, so no
    partial result is returned.

    Args:
        client: Feed queries for the source server.
        selected_workspaces: Selected source workspace name by source workspace ID.
        workspace_mappings: Destination workspace name by source workspace name.
    """
    discovery_activity("Listing source feeds...")
    source_feeds = list(client.list_feeds())
    in_scope = [
        feed
        for feed in source_feeds
        if feed.workspace is not None and feed.workspace in selected_workspaces
    ]
    out_of_scope_count = len(source_feeds) - len(in_scope)
    _logger.info(
        "Feeds listed: returned=%d in_selected_workspaces=%d out_of_scope=%d",
        len(source_feeds),
        len(in_scope),
        out_of_scope_count,
    )

    feeds: List[DiscoveredFeed] = []
    package_count = 0
    discovery_activity("Scanning feed packages...")
    for feed in sorted(
        in_scope,
        key=lambda f: (selected_workspaces[f.workspace or ""], f.name, f.id),
    ):
        source_workspace = selected_workspaces[feed.workspace or ""]
        recorded = DiscoveredFeed(
            id=feed.id,
            name=feed.name,
            description=feed.description,
            platform=feed.platform,
            source_workspace=source_workspace,
            ready=feed.ready,
            package_sources=tuple(feed.package_sources),
            decision="include",
        )
        destination_workspace = workspace_mappings.get(source_workspace)
        if destination_workspace is None:
            _logger.info(
                "Feed excluded: feed=%s workspace=%s reason=%s",
                feed.id,
                source_workspace,
                FeedExclusionReason.NO_WORKSPACE_MAPPING.value,
            )
            feeds.append(
                recorded.model_copy(
                    update={
                        "decision": "exclude",
                        "exclusion_reasons": (FeedExclusionReason.NO_WORKSPACE_MAPPING,),
                    }
                )
            )
            discovery_found(**{"feeds (plan only)": len(feeds), "packages": package_count})
            continue

        try:
            packages = [_package(package) for package in client.list_packages(feed.id)]
        except Exception as exc:
            _logger.error(
                "Feed package listing failed: feed=%s workspace=%s error=%s",
                feed.id,
                source_workspace,
                type(exc).__name__,
            )
            raise
        discovered = recorded.model_copy(
            update={
                "destination_workspace": destination_workspace,
                "packages": tuple(sorted(packages, key=lambda p: (p.file_name, p.id))),
            }
        )
        _logger.info(
            "Feed packages listed: feed=%s workspace=%s packages=%d bytes=%d "
            "unknown_size=%d missing_md5=%d",
            feed.id,
            source_workspace,
            discovered.package_count,
            discovered.total_bytes,
            discovered.unknown_size_count,
            sum(1 for p in packages if p.md5 is None),
        )
        feeds.append(discovered)
        package_count += discovered.package_count
        discovery_found(**{"feeds (plan only)": len(feeds), "packages": package_count})

    discovery = FeedDiscovery(feeds=tuple(feeds), out_of_scope_count=out_of_scope_count)
    _logger.info(
        "Feed discovery finished: included=%d excluded=%d out_of_scope=%d packages=%d bytes=%d",
        len(discovery.included),
        len(discovery.feeds) - len(discovery.included),
        out_of_scope_count,
        discovery.package_count,
        discovery.total_bytes,
    )
    return discovery
