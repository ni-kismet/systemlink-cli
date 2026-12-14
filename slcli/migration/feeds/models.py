"""Versioned compact models for SLS feed discovery and planning."""

from enum import Enum
from typing import Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, computed_field

from slcli.migration.schema import VersionedModel

FeedDecision = Literal["include", "exclude"]
FeedAction = Literal["create", "reuse", "accept_existing", "skip"]
PackageAction = Literal["upload", "accept_existing", "content_conflict"]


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


class FeedConflict(str, Enum):
    """How a same-name destination feed differs from the planned feed."""

    PLATFORM = "platform"
    DESCRIPTION = "description"


class PackageConflict(str, Enum):
    """Why a same-name destination package is not accepted as the source package."""

    MD5_MISMATCH = "md5_mismatch"
    SIZE_MISMATCH = "size_mismatch"
    UNVERIFIABLE = "unverifiable"


class _Persisted(BaseModel):
    model_config = ConfigDict(frozen=True)


class PackageReconciliation(_Persisted):
    """The destination decision for one planned package."""

    package_id: str
    action: PackageAction
    destination_package_id: Optional[str] = None
    conflict: Optional[PackageConflict] = None


class FeedReconciliation(_Persisted):
    """The destination decision for one planned feed."""

    action: FeedAction
    destination_workspace_id: Optional[str] = None
    destination_feed_id: Optional[str] = None
    matching_feed_ids: Tuple[str, ...] = ()
    conflicts: Tuple[FeedConflict, ...] = ()
    packages: Tuple[PackageReconciliation, ...] = ()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def upload_count(self) -> int:
        """Return the number of source packages absent from the destination."""
        return sum(package.action == "upload" for package in self.packages)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def accepted_count(self) -> int:
        """Return the number of source packages already present with matching content."""
        return sum(package.action == "accept_existing" for package in self.packages)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def content_conflict_count(self) -> int:
        """Return the number of same-name packages with unverifiable or different content."""
        return sum(package.action == "content_conflict" for package in self.packages)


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
    reconciliation: Optional[FeedReconciliation] = None
    """Plan-time preview for included feeds; apply rechecks before writing."""
    reconciliation_error_status: Optional[int] = None
    """HTTP 401/403 when destination authorization prevented reconciliation."""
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
    destination_feed_count: Optional[int] = None
    """Visible destination feed count when the plan includes feeds to create."""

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
