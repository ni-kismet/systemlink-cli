"""Tests for the migration flow composition."""

from typing import Any, List, Tuple
from unittest.mock import MagicMock


class _Completed:
    def __init__(self, value: Any) -> None:
        self._value = value
        self.state = MagicMock()
        self.state.is_completed.return_value = True

    def wait(self) -> None:
        pass

    def result(self) -> Any:
        return self._value


class _FakeTask:
    def __init__(self, value: Any) -> None:
        self._value = value
        self.calls: List[Tuple[Any, ...]] = []

    def submit(self, *args: Any) -> _Completed:
        self.calls.append(args)
        return _Completed(self._value)
