"""Tests for stopping a migration on Ctrl+C."""

import signal
from typing import Any, Callable, List, Literal

import pytest

from slcli.migration import interrupt
from slcli.migration.interrupt import stop_on_interrupt


def _handler() -> Callable[[int, Any], None]:
    handler = signal.getsignal(signal.SIGINT)
    assert callable(handler)
    return handler


@pytest.mark.parametrize("command", ["run", "plan"])
def test_first_interrupt_stops_and_second_exits_immediately(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: Literal["run", "plan"],
) -> None:
    exits: List[int] = []
    monkeypatch.setattr(interrupt.os, "_exit", exits.append)

    with stop_on_interrupt("run-id", command):
        with pytest.raises(KeyboardInterrupt):
            _handler()(signal.SIGINT, None)
        assert not exits
        _handler()(signal.SIGINT, None)

    assert exits == [130]
    assert f"slcli migrate {command} --migration-id run-id" in capsys.readouterr().err


def test_previous_handler_is_restored() -> None:
    previous = signal.getsignal(signal.SIGINT)

    with stop_on_interrupt("run-id", "run"):
        assert signal.getsignal(signal.SIGINT) is not previous

    assert signal.getsignal(signal.SIGINT) is previous
