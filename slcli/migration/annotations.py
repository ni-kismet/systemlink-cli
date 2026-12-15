"""Property annotations that mark migrated destination resources.

Every migrated file, product, and result carries the identity annotations below.
Each check should use only the annotations its question needs:

- Did *this* migration write it? ``MIGRATION_ID`` alone answers this; a
  migration has exactly one source server. Batch reconciliation of products and
  files uses it.
- Did *any* migration from this source write it? ``SOURCE_HOSTNAME`` selects
  the candidates, since other migrations have different migration IDs. Global
  reconciliation during planning, and the cleanup of incomplete results, use it.
- Which source resource is it a copy of? ``SOURCE_ID`` maps a destination record
  back to the discovered item. Source IDs are only unique within one source
  server, so they are always paired with ``MIGRATION_ID`` or ``SOURCE_HOSTNAME``.
"""

from datetime import datetime, timezone

SOURCE_ID = "Migration.SourceId"
"""ID of the source resource that a destination resource was copied from."""
SOURCE_HOSTNAME = "Migration.SourceHostname"
"""Hostname of the source server; groups the writes of every migration from it."""
MIGRATION_ID = "Migration.Id"
"""ID of the migration run that wrote the destination resource."""
STATUS = "Migration.Status"
STARTED_AT = "Migration.StartedAt"
"""When the migration wrote the resource; the earliest per migration is when it started."""
COMPLETED_AT = "Migration.CompletedAt"
UNRESOLVED_FILE_IDS = "Migration.UnresolvedFileIds"
INCOMPLETE = "INCOMPLETE"
COMPLETE = "COMPLETE"


def annotation_time() -> str:
    """Return the current UTC time as written to ``STARTED_AT`` and ``COMPLETED_AT``."""
    return datetime.now(timezone.utc).isoformat()
