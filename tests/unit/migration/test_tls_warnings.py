"""Tests for migration TLS warning limits."""

import warnings
from pathlib import Path

import pytest
from urllib3.exceptions import InsecureRequestWarning

from slcli.migration.run_log import run_log
from slcli.migration.tls_warnings import bounded_tls_warnings


@pytest.mark.parametrize("through_run_log", [False, True])
def test_insecure_warnings_are_bounded_per_host(tmp_path: Path, through_run_log: bool) -> None:
    """Repeated requests warn once per host without suppressing unrelated warnings."""
    before = warnings.filters[:]
    context = run_log(tmp_path / "migration.log") if through_run_log else bounded_tls_warnings()
    with pytest.warns(Warning) as recorded:
        with context:
            for host in ("one", "one", "one", "two", "two"):
                with warnings.catch_warnings():
                    warnings.simplefilter("always", InsecureRequestWarning)
                    warnings.warn(
                        f"Unverified HTTPS request is being made to host '{host}'.",
                        InsecureRequestWarning,
                    )
            warnings.warn("another warning", UserWarning)

    assert [str(w.message) for w in recorded] == [
        "Unverified HTTPS request is being made to host 'one'.",
        "Unverified HTTPS request is being made to host 'two'.",
        "another warning",
    ]
    assert warnings.filters == before
