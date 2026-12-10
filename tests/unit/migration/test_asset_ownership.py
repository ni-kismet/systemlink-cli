"""Tests for the durable asset ownership checkpoints."""

from pathlib import Path

import pytest

from slcli.migration.assets.models import OwnershipCheckpoint, OwnershipKind
from slcli.migration.assets.ownership import OwnershipLog, load_checkpoints


def _checkpoint(source_id: str, kind: OwnershipKind = "create") -> OwnershipCheckpoint:
    return OwnershipCheckpoint(source_id=source_id, kind=kind)


def test_load_returns_each_assets_last_checkpoint_across_batches(tmp_path: Path) -> None:
    """A later checkpoint for an asset replaces its earlier one."""
    first_batch = OwnershipLog(tmp_path, 0)
    first_batch.record(_checkpoint("a1", "create"))
    first_batch.record(_checkpoint("a1", "adopt"))
    OwnershipLog(tmp_path, 1).record(_checkpoint("a2"), _checkpoint("a3"))

    assert load_checkpoints(tmp_path) == {
        "a1": _checkpoint("a1", "adopt"),
        "a2": _checkpoint("a2"),
        "a3": _checkpoint("a3"),
    }


def test_load_returns_nothing_before_any_checkpoint(tmp_path: Path) -> None:
    """A migration that has not checkpointed any asset has no log directory."""
    assert load_checkpoints(tmp_path / "ownership") == {}


def test_load_rejects_an_asset_checkpointed_in_more_than_one_batch(tmp_path: Path) -> None:
    """Batch logs are not ordered, so an asset's latest checkpoint across them is unknown."""
    OwnershipLog(tmp_path, 2).record(_checkpoint("a1", "adopt"))
    OwnershipLog(tmp_path, 10).record(_checkpoint("a1", "create"))

    with pytest.raises(ValueError, match="a1 has ownership checkpoints in 10.jsonl and 2.jsonl"):
        load_checkpoints(tmp_path)


def test_load_ignores_an_interrupted_final_line(tmp_path: Path) -> None:
    """A final line without its newline was never flushed, so it proves nothing."""
    OwnershipLog(tmp_path, 0).record(_checkpoint("a1"))
    with (tmp_path / "0.jsonl").open("ab") as log:
        log.write(_checkpoint("a2").model_dump_json().encode("utf-8"))

    assert load_checkpoints(tmp_path) == {"a1": _checkpoint("a1")}


def test_record_replaces_an_interrupted_final_line(tmp_path: Path) -> None:
    """The next checkpoint overwrites a partial line instead of joining it."""
    log = OwnershipLog(tmp_path, 0)
    log.record(_checkpoint("a1"))
    with (tmp_path / "0.jsonl").open("ab") as file:
        file.write(b'{"source_id": "a')

    log.record(_checkpoint("a2"))

    assert len((tmp_path / "0.jsonl").read_bytes().splitlines()) == 2
    assert load_checkpoints(tmp_path) == {"a1": _checkpoint("a1"), "a2": _checkpoint("a2")}
