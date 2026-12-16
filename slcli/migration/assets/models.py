"""Versioned compact models for Asset Service discovery and reconciliation."""

from typing import Dict, Literal, Optional, Tuple

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from slcli.migration.schema import VersionedModel

AssetDecision = Literal["include", "exclude"]
UnmappedFileLinkCause = Literal["workspace-not-selected", "source-file-missing"]
ApplicationAction = Literal[
    "created", "recreated", "accepted-existing", "resumed", "conflict", "failed"
]
ApplicationConflict = Literal["custom-calibration-interval", "file-links"]


class _Persisted(BaseModel):
    model_config = ConfigDict(frozen=True)


class AssetIdentification(_Persisted):
    """Fields that Asset Service uses to identify an asset uniquely.

    A model or vendor can have a number, a name, or both. Asset Service matches by number
    when it is set, else by name. A valid identification has at least one of the two for
    each.
    """

    serial_number: str
    """The serial number, or the system's minion ID when the asset has no serial number."""
    model_name: Optional[str] = None
    model_number: Optional[int] = None
    vendor_name: Optional[str] = None
    vendor_number: Optional[int] = None


class AssetLocation(_Persisted):
    """Supported source location fields needed to transform an asset."""

    minion_id: Optional[str] = None
    """Minion ID of the owning system, when the asset is system-located."""
    physical_location: Optional[str] = None
    parent: Optional[str] = None
    resource_uri: Optional[str] = None
    slot_number: Optional[int] = None
    asset_presence: Optional[str] = None


class UnmappedFileLink(_Persisted):
    """A source file link with no destination file ID in the parent file map."""

    file_id: str
    cause: Optional[UnmappedFileLinkCause] = None
    """Why the link is unmapped, or None when the cause cannot be determined."""


class DiscoveredAsset(_Persisted):
    """Compact source asset metadata and its migration planning decision."""

    id: str
    workspace: str
    decision: Optional[AssetDecision] = None
    """The planning decision, or None until the asset is planned."""
    discovery_type: Optional[str] = None
    name: Optional[str] = None
    model_name: Optional[str] = None
    model_number: Optional[int] = None
    serial_number: Optional[str] = None
    vendor_name: Optional[str] = None
    vendor_number: Optional[int] = None
    bus_type: Optional[str] = None
    part_number: Optional[str] = None
    firmware_version: Optional[str] = None
    hardware_version: Optional[str] = None
    visa_resource_name: Optional[str] = None
    is_ni_asset: Optional[bool] = None
    asset_type: Optional[str] = None
    custom_calibration_interval: Optional[int] = None
    location: AssetLocation = Field(default_factory=AssetLocation)
    supports_self_calibration: bool = False
    supports_external_calibration: bool = False
    file_ids: Tuple[str, ...] = ()
    updated_at: Optional[AwareDatetime] = None
    keywords: Tuple[str, ...] = ()
    properties: Dict[str, str] = Field(default_factory=dict)
    destination_workspace: Optional[str] = None
    missing_destination_system: bool = False
    """True when no destination system has the source minion ID."""
    unmapped_file_links: Tuple[UnmappedFileLink, ...] = ()
    exclusion_reason: Optional[str] = None
    existing_destination_id: Optional[str] = None
    """The unannotated destination asset to accept as existing, or None to create one."""
    existing_in_other_workspace: bool = False
    """True when the accepted-existing asset is outside the mapped destination workspace."""


class AssetDiscovery(_Persisted, VersionedModel):
    """Persisted asset discovery results for later migration stages.

    Planning moves assets that earlier migrations completed from ``assets`` to
    ``previously_migrated``.
    """

    assets: Tuple[DiscoveredAsset, ...] = ()
    previously_migrated: Tuple[DiscoveredAsset, ...] = ()
    out_of_scope_count: int = 0


class MigratedAsset(_Persisted):
    """A source asset and the destination asset this migration wrote for it."""

    source_id: str
    destination_id: str


class AssetBatchReconciliation(_Persisted):
    """What this migration already wrote for one batch of planned assets."""

    batch: int
    to_migrate: Tuple[str, ...] = ()
    """Source IDs of the assets still to migrate, including incomplete ones."""
    already_migrated: Tuple[MigratedAsset, ...] = ()
    incomplete: Tuple[MigratedAsset, ...] = ()


class AssetBatchFailure(_Persisted):
    """A batch, or subset of its assets, that needs another reconcile/apply attempt."""

    batch: int
    source_ids: Tuple[str, ...]
    error_type: str


class AssetApplication(_Persisted):
    """What applying the plan did to one planned asset."""

    source_id: str
    action: ApplicationAction
    destination_id: Optional[str] = None
    conflicts: Tuple[ApplicationConflict, ...] = ()
    """Destination configuration the migration left unchanged because it differs."""
    reason: Optional[str] = None
    """The destination error that made the asset a conflict or a failure."""


class AssetBatchResult(_Persisted):
    """How one batch of planned assets reconciled with the destination and was applied."""

    reconciliation: AssetBatchReconciliation
    applications: Tuple[AssetApplication, ...] = ()


class AssetMigration(_Persisted):
    """Outcomes of migrating the planned assets."""

    batches: Tuple[AssetBatchReconciliation, ...] = ()
    applications: Tuple[AssetApplication, ...] = ()
    failures: Tuple[AssetBatchFailure, ...] = ()
