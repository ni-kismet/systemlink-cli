"""Server evidence for tests that create migration runs directly."""

from typing import TypedDict

from slcli.migration.trust import ServerEvidence


class Servers(TypedDict):
    """Keyword arguments of ``create_migration_run`` that carry server evidence."""

    source_server: ServerEvidence
    destination_server: ServerEvidence


SERVERS: Servers = {
    "source_server": ServerEvidence(url="https://source"),
    "destination_server": ServerEvidence(url="https://destination"),
}
