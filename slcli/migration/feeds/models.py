"""Versioned compact models for SLS feed discovery and planning."""

from enum import Enum
from typing import Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, computed_field

from slcli.migration.schema import VersionedModel

FeedDecision = Literal["include", "exclude"]


class FeedExclusionReason(str, Enum):
    """Why a discovered feed will not be migrated."""

    NO_WORKSPACE_MAPPING = "no_workspace_mapping"
    INVALID_NAME = "invalid_name"
    UNSUPPORTED_PLATFORM = "unsupported_platform"
    INVALID_PACKAGES = "invalid_packages"
    DUPLICATE_DESTINATION_NAME = "duplicate_destination_name"


class PackageIssue(str, Enum):
    """A destination constraint that a package fails."""

    INCOMPATIBLE_EXTENSION = "incompatible_extension"
    FILE_NAME_TOO_LONG = "file_name_too_long"
    TOO_LARGE = "too_large"
    INVALID_FILE_NAME = "invalid_file_name"


class FeedWarning(str, Enum):
    """A planning note about a feed that does not exclude it."""

    NAME_CHANGED = "name_changed"
    DESCRIPTION_TRUNCATED = "description_truncated"
    PACKAGE_SOURCES_NOT_MIGRATED = "package_sources_not_migrated"
    FEED_NOT_READY = "feed_not_ready"
    PACKAGES_WITHOUT_MD5 = "packages_without_md5"
    PACKAGES_WITHOUT_SIZE = "packages_without_size"
    SHARED_PACKAGES = "shared_packages"


class _Persisted(BaseModel):
    model_config = ConfigDict(frozen=True)


class DiscoveredPackage(_Persisted):
    """Compact source package metadata needed to transfer one package."""

    id: str
    file_name: str
    download_path: Optional[str] = None
    """The SLS ``fileUri``, for example ``/nirepo/v1/files/packages/{fileName}``."""
    size_bytes: Optional[int] = None
    md5: Optional[str] = None
    """Lowercase hex MD5, or None when the source has none."""
    issues: Tuple[PackageIssue, ...] = ()


class DiscoveredFeed(_Persisted):
    """A source feed, its packages, and its migration planning decision.

    Discovery records the source values unchanged. Planning fills in the
    destination values, issues, warnings, and the final decision.
    """

    id: str
    name: str
    description: Optional[str] = None
    platform: str
    """The platform as SLS returns it, for example ``windows``."""
    source_workspace: str
    destination_workspace: Optional[str] = None
    """The mapped destination workspace name; None when the workspace is unmapped."""
    ready: Optional[bool] = None
    package_sources: Tuple[str, ...] = ()
    packages: Tuple[DiscoveredPackage, ...] = ()

    destination_name: Optional[str] = None
    """The name to create the feed with on the destination.

    SystemLink Enterprise restricts feed names more than SLS, so this is the
    source name rewritten to satisfy those rules (see ``destination_feed_name``).
    """
    destination_description: Optional[str] = None
    destination_platform: Optional[str] = None
    duplicate_name_feed_ids: Tuple[str, ...] = ()
    detail: Optional[str] = None
    warnings: Tuple[FeedWarning, ...] = ()

    decision: FeedDecision
    exclusion_reasons: Tuple[FeedExclusionReason, ...] = ()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def package_count(self) -> int:
        """Return the number of packages in the feed."""
        return len(self.packages)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_bytes(self) -> int:
        """Return the total size of the packages whose size is known."""
        return sum(p.size_bytes for p in self.packages if p.size_bytes is not None)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unknown_size_count(self) -> int:
        """Return the number of packages without a known size."""
        return sum(1 for p in self.packages if p.size_bytes is None)


class FeedDiscovery(_Persisted, VersionedModel):
    """Every feed in the selected source workspaces, plus a count of the others."""

    feeds: Tuple[DiscoveredFeed, ...] = ()
    out_of_scope_count: int = 0

    @property
    def included(self) -> Tuple[DiscoveredFeed, ...]:
        """Return the feeds that will be migrated."""
        return tuple(feed for feed in self.feeds if feed.decision == "include")

    @computed_field  # type: ignore[prop-decorator]
    @property
    def package_count(self) -> int:
        """Return the number of packages in included feeds."""
        return sum(feed.package_count for feed in self.included)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def total_bytes(self) -> int:
        """Return the known package bytes in included feeds, counting each copy."""
        return sum(feed.total_bytes for feed in self.included)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def unknown_size_count(self) -> int:
        """Return the number of packages without a known size in included feeds."""
        return sum(feed.unknown_size_count for feed in self.included)
