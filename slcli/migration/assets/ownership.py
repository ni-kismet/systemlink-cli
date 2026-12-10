"""Durable records of the destination assets that a migration creates or adopts."""

import os
from pathlib import Path
from typing import BinaryIO, Dict, Literal

from pydantic import ConfigDict

from slcli.migration.schema import VersionedModel

OwnershipKind = Literal["create", "adopt"]


class OwnershipCheckpoint(VersionedModel):
    """Proof that this migration created or adopted the destination asset for a source asset."""

    model_config = ConfigDict(frozen=True)

    source_id: str
    kind: OwnershipKind


class OwnershipLog:
    """Append-only checkpoints of one batch, written before the request they authorize."""

    def __init__(self, directory: Path, batch: int) -> None:
        """Use the batch's own file in ``directory``, so concurrent batches never share one.

        Args:
            directory: Directory holding every batch's checkpoints for one migration.
            batch: Index of the batch that writes this log.
        """
        self._path = directory / f"{batch}.jsonl"

    def record(self, *checkpoints: OwnershipCheckpoint) -> None:
        """Append checkpoints and flush them to disk together before returning."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        created = not self._path.exists()
        with self._path.open("a+b") as log:
            _drop_partial_line(log)
            log.write(
                b"".join(
                    checkpoint.model_dump_json().encode("utf-8") + b"\n"
                    for checkpoint in checkpoints
                )
            )
            log.flush()
            os.fsync(log.fileno())
        if created:
            _sync_directory(self._path.parent)


def _sync_directory(directory: Path) -> None:
    """Flush a new file's directory entry on platforms that allow it."""
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _drop_partial_line(log: BinaryIO) -> None:
    """Remove a final line that an interrupted append left without its newline.

    That checkpoint was never flushed, so the request it would authorize was never sent.
    """
    if log.seek(0, os.SEEK_END) == 0:
        return
    log.seek(-1, os.SEEK_END)
    if log.read(1) == b"\n":
        return
    log.seek(0)
    log.truncate(log.read().rfind(b"\n") + 1)


def load_checkpoints(directory: Path) -> Dict[str, OwnershipCheckpoint]:
    """Return each source asset's last checkpoint from every batch log.

    A final line without its newline was interrupted before it was flushed, and is ignored.

    Raises:
        ValueError: If a source asset has checkpoints in more than one batch log. Logs
            are not ordered relative to each other, so the latest checkpoint is unknown.
    """
    checkpoints: Dict[str, OwnershipCheckpoint] = {}
    batch_logs: Dict[str, Path] = {}
    for path in sorted(directory.glob("*.jsonl")):
        data = path.read_bytes()
        for line in data[: data.rfind(b"\n") + 1].splitlines():
            checkpoint = OwnershipCheckpoint.model_validate_json(line)
            first_log = batch_logs.setdefault(checkpoint.source_id, path)
            if first_log != path:
                raise ValueError(
                    f"Source asset {checkpoint.source_id} has ownership checkpoints in "
                    f"{first_log.name} and {path.name}"
                )
            checkpoints[checkpoint.source_id] = checkpoint
    return checkpoints
