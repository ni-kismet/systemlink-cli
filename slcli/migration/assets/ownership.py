"""Records of the destination assets that a migration creates or adopts."""

from typing import Literal

from pydantic import ConfigDict

from slcli.migration.schema import VersionedModel

OwnershipKind = Literal["create", "adopt"]


class OwnershipCheckpoint(VersionedModel):
    """Proof that this migration created or adopted the destination asset for a source asset."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    kind: OwnershipKind
