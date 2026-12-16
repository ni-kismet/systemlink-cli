"""Write planned assets to the destination.

The plan decides what to do with an asset that this migration has not completed:

- No existing destination asset is planned and none is annotated for this migration: create it.
- No existing destination asset is planned, but this migration annotated one: it created that
  asset in an earlier attempt, so delete the incomplete asset and create it again.
- An unannotated destination asset is planned: annotate it and merge file links into it.
- The planned destination asset is already annotated for this migration: merge file links.

Work in progress: calibration history is not migrated yet, so every written asset stays
``Migration.Status=INCOMPLETE``. Marking an asset complete would make reconciliation and
planning skip it before its history is migrated.
"""

from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from slcli.migration.annotations import SOURCE_ID
from slcli.migration.assets.client import DestinationAsset
from slcli.migration.assets.models import (
    ApplicationConflict,
    AssetApplication,
    AssetBatchReconciliation,
    DiscoveredAsset,
)
from slcli.migration.assets.transform import (
    TransformContext,
    annotate_request,
    create_request,
    mapped_file_ids,
)
from slcli.migration.assets.writer import AssetCreate, AssetDestination, AssetUpdate, ItemFailure


def apply_assets(
    assets: Sequence[DiscoveredAsset],
    reconciliation: AssetBatchReconciliation,
    destination_assets: Mapping[str, DestinationAsset],
    destination: AssetDestination,
    context: TransformContext,
) -> Tuple[AssetApplication, ...]:
    """Create, recreate, accept as existing, or resume this migration's incomplete assets.

    Each asset reports its own outcome. A request that raises propagates, and the next
    reconciliation recovers from the destination's state.

    Args:
        assets: The batch's planned assets.
        reconciliation: What this migration already wrote for the batch.
        destination_assets: The destination assets that share the batch's serial numbers,
            by ID.
        destination: Destination Asset Service writer.
        context: Annotation, workspace, and file mapping inputs.

    Returns:
        An application for each asset still to migrate, in batch order.
    """
    to_migrate = set(reconciliation.to_migrate)
    written = {
        migrated.source_id: migrated.destination_id for migrated in reconciliation.incomplete
    }
    pending = [asset for asset in assets if asset.id in to_migrate]
    outcomes: Dict[str, AssetApplication] = {}
    requests: Dict[str, AssetCreate] = {}
    to_create: List[DiscoveredAsset] = []
    to_delete: List[Tuple[DiscoveredAsset, str]] = []
    to_accept: List[Tuple[DiscoveredAsset, DestinationAsset]] = []
    to_resume: List[Tuple[DiscoveredAsset, DestinationAsset]] = []
    for asset in pending:
        written_id = written.get(asset.id)
        planned_id = asset.existing_destination_id
        if planned_id is None:
            try:
                requests[asset.id] = create_request(asset, context)
            except ValueError as exc:
                outcomes[asset.id] = AssetApplication(
                    source_id=asset.id, action="failed", reason=str(exc)
                )
                continue
            if written_id is None:
                to_create.append(asset)
            else:
                to_delete.append((asset, written_id))
        elif written_id is None:
            existing = destination_assets.get(planned_id)
            reason = _acceptance_conflict(existing)
            if existing is None or reason:
                outcomes[asset.id] = AssetApplication(
                    source_id=asset.id,
                    action="conflict",
                    destination_id=planned_id,
                    reason=reason,
                )
            else:
                to_accept.append((asset, existing))
        elif written_id == planned_id:
            to_resume.append((asset, destination_assets[written_id]))
        else:
            outcomes[asset.id] = AssetApplication(
                source_id=asset.id,
                action="conflict",
                destination_id=written_id,
                reason=f"this migration annotated destination asset {written_id}, "
                f"but the plan accepts {planned_id}",
            )

    recreated = _delete_incomplete(to_delete, destination, outcomes)
    _create(
        [*to_create, *(asset for asset, _ in to_delete if asset.id in recreated)],
        requests,
        recreated,
        destination,
        outcomes,
    )
    _merge(to_accept, to_resume, destination, context, outcomes)
    return tuple(outcomes[asset.id] for asset in pending)


def _acceptance_conflict(existing: Optional[DestinationAsset]) -> Optional[str]:
    """Return why a planned destination asset can no longer be accepted, if it cannot."""
    if existing is None:
        return "the destination asset the plan accepts no longer exists"
    properties = existing.properties or {}
    if any(name == SOURCE_ID or name.startswith("Migration.") for name in properties):
        return "the destination asset the plan accepts has been annotated since planning"
    return None


def _delete_incomplete(
    candidates: Sequence[Tuple[DiscoveredAsset, str]],
    destination: AssetDestination,
    outcomes: Dict[str, AssetApplication],
) -> Dict[str, str]:
    """Delete the incomplete assets that this migration created, and return the deleted IDs.

    Returns:
        The deleted destination ID of each asset to create again, by source ID.
    """
    result = destination.delete_assets([destination_id for _, destination_id in candidates])
    recreated: Dict[str, str] = {}
    for asset, destination_id in candidates:
        failure = result.failed.get(destination_id)
        if failure is None and destination_id in result.deleted:
            recreated[asset.id] = destination_id
        else:
            outcomes[asset.id] = _failed(asset, failure, destination_id)
    return recreated


def _create(
    assets: Sequence[DiscoveredAsset],
    requests: Mapping[str, AssetCreate],
    recreated: Mapping[str, str],
    destination: AssetDestination,
    outcomes: Dict[str, AssetApplication],
) -> None:
    result = destination.create_assets([requests[asset.id] for asset in assets])
    for asset in assets:
        destination_id = result.created.get(asset.id)
        if destination_id is not None:
            outcomes[asset.id] = AssetApplication(
                source_id=asset.id,
                action="recreated" if asset.id in recreated else "created",
                destination_id=destination_id,
            )
        else:
            outcomes[asset.id] = _failed(asset, result.failed.get(asset.id))


def _failed(
    asset: DiscoveredAsset, failure: Optional[ItemFailure], destination_id: Optional[str] = None
) -> AssetApplication:
    return AssetApplication(
        source_id=asset.id,
        action="conflict" if failure and failure.already_exists else "failed",
        destination_id=destination_id,
        reason=failure.description if failure else "NotAcknowledged",
    )


def _merge(
    to_accept: Sequence[Tuple[DiscoveredAsset, DestinationAsset]],
    to_resume: Sequence[Tuple[DiscoveredAsset, DestinationAsset]],
    destination: AssetDestination,
    context: TransformContext,
    outcomes: Dict[str, AssetApplication],
) -> None:
    """Annotate accepted-existing assets, then merge file links into each one in place."""
    annotated = destination.update_assets(
        [annotate_request(asset, existing, context) for asset, existing in to_accept]
    )
    accepted_ids = {existing.id for _, existing in to_accept}
    merging: List[Tuple[DiscoveredAsset, DestinationAsset]] = []
    for asset, existing in [*to_accept, *to_resume]:
        if existing.id in accepted_ids and existing.id not in annotated.updated:
            outcomes[asset.id] = _failed(asset, annotated.failed.get(existing.id), existing.id)
        else:
            merging.append((asset, existing))

    conflicts: Dict[str, List[ApplicationConflict]] = {}
    merges: List[AssetUpdate] = []
    for asset, existing in merging:
        conflicts[asset.id] = []
        if asset.custom_calibration_interval != existing.custom_calibration_interval:
            conflicts[asset.id].append("custom-calibration-interval")
        merged = _merged_file_ids(asset, existing, context)
        if merged is None:
            conflicts[asset.id].append("file-links")
        elif merged != list(existing.file_ids or ()):
            merges.append(AssetUpdate(id=existing.id, file_ids=merged))
    merged_links = destination.update_assets(merges)
    for asset, existing in merging:
        if existing.id in merged_links.failed:
            conflicts[asset.id].append("file-links")
        outcomes[asset.id] = AssetApplication(
            source_id=asset.id,
            action="accepted-existing" if existing.id in accepted_ids else "resumed",
            destination_id=existing.id,
            conflicts=tuple(conflicts[asset.id]),
        )


def _merged_file_ids(
    asset: DiscoveredAsset, existing: DestinationAsset, context: TransformContext
) -> Optional[List[str]]:
    """Return the destination's links plus the missing mapped links, or None if invalid.

    Destination-only links stay. The destination validates the merged set's size.
    """
    current = list(existing.file_ids or ())
    merged = list(dict.fromkeys([*current, *mapped_file_ids(asset, context)]))
    if any(not file_id.strip() for file_id in merged):
        return None
    return merged
