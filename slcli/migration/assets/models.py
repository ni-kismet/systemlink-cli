"""Versioned compact models for Asset Service discovery and reconciliation."""

from typing import Dict, Literal, Optional, Tuple

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from slcli.migration.schema import VersionedModel

AssetDecision = Literal["include", "exclude"]
UnmappedFileLinkCause = Literal["workspace-not-selected", "source-file-missing"]
ReconciliationDecision = Literal[
    "create", "skipped", "recreate", "resume-merge", "accepted-existing", "conflict"
]
OwnershipKind = Literal["create", "adopt"]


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


class AssetDiscovery(_Persisted, VersionedModel):
    """Persisted asset discovery results for later migration stages."""

    assets: Tuple[DiscoveredAsset, ...] = ()
    out_of_scope_count: int = 0


class AssetReconciliation(_Persisted):
    """How a planned asset reconciles with the existing destination asset, if any."""

    source_id: str
    decision: ReconciliationDecision
    destination_id: Optional[str] = None
    """The matching destination asset, or None when there is no single match."""
    reason: Optional[str] = None
    """Why the asset is a conflict."""
    expected_workspace: Optional[str] = None
    """The workspace the asset is mapped to. 

    Set only when the accepted existing asset is in a different workspace.
    """


class OwnershipCheckpoint(_Persisted, VersionedModel):
    """Proof that this migration created or adopted the destination asset for a source asset."""

    source_id: str
    kind: OwnershipKind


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
    """A batch of planned assets that could not be reconciled."""

    batch: int
    source_ids: Tuple[str, ...]
    error_type: str


class AssetMigration(_Persisted):
    """Outcomes of migrating the planned assets."""

    batches: Tuple[AssetBatchReconciliation, ...] = ()
    failures: Tuple[AssetBatchFailure, ...] = ()
