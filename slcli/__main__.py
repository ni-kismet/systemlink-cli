"""Entry point for the SystemLink CLI application.

Performs system trust store injection (via truststore) before loading the main CLI.
Environment controls:
    SLCLI_DISABLE_OS_TRUST=1  -> skip injection
    SLCLI_FORCE_OS_TRUST=1    -> raise if injection fails
    SLCLI_DEBUG_OS_TRUST=1    -> show traceback on injection failure
"""

from __future__ import annotations

import os
import sys

if not __package__:
    # Run as a directory script (`python slcli`): the package directory is first on
    # sys.path, so modules such as slcli/platform.py would shadow the standard library.
    _package_dir = os.path.dirname(os.path.abspath(__file__))
    sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _package_dir]
    sys.path.insert(0, os.path.dirname(_package_dir))

# Use absolute import to remain robust when executed as a standalone script
# (e.g. PyInstaller / Homebrew launcher contexts)
from slcli.ssl_trust import inject_os_trust  # noqa: E402,I100,I202

# Perform trust injection before importing the main CLI so that any subsequent
# imports of requests-based utilities see the patched SSL configuration.
inject_os_trust()

from slcli.main import cli  # noqa: E402,I100,I202

if __name__ == "__main__":
    cli()
