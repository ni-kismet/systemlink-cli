"""Tests for the migration flow composition."""

from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

from slcli.migration.assets.models import AssetDiscovery
from slcli.migration.files.models import FileDiscovery, FileTransfer
from slcli.migration.flows.migrate import MigrationOutcome, migrate_flow
from slcli.migration.state import MigrationDiscovery
from slcli.migration.testmonitor.models import TestMonitorDiscovery, TestMonitorMigration
from slcli.migration.workspace_client import Workspace
from slcli.migration.workspaces import DiscoveredWorkspaces, MappedWorkspace, WorkspaceMapping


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
