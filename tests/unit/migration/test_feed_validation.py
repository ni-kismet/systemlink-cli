"""Tests for feed and package destination constraints."""

from typing import Optional, Tuple

import pytest

from slcli.migration.feeds.models import PackageIssue
from slcli.migration.feeds.validation import (
    destination_feed_name,
    destination_platform,
    package_issues,
    truncate_description,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Drivers 2024-a_b", "Drivers 2024-a_b"),
        ("2024 drivers", "drivers"),
        ("_private", "private"),
        (".NET packages", "NET packages"),
        ("  padded", "padded"),
        ("Café", "Cafe"),
        ("\ufb01les", "files"),
        ("\uff21pps", "Apps"),
        ("Évian", "Evian"),
        ("a/b.c", "a_b_c"),
        ("Straße ø", "Stra_e _"),
        ("Lab 実験", "Lab __"),
        ("", None),
        ("123 ._", None),
        ("ß", None),
    ],
)
def test_destination_feed_name(name: str, expected: Optional[str]) -> None:
    """Names fold to ASCII, start with a letter, and replace invalid characters."""
    assert destination_feed_name(name) == expected


def test_destination_feed_name_truncates_after_sanitizing() -> None:
    """The limit applies to the sanitized name, not the source name."""
    assert destination_feed_name("1" + "a" * 100) == "a" * 100
    assert destination_feed_name("a" * 101) == "a" * 100


@pytest.mark.parametrize(
    ("description", "expected", "truncated"),
    [
        (None, None, False),
        ("a" * 500, "a" * 500, False),
        ("a" * 501, "a" * 500, True),
        ("a" * 499 + "\U0001f600", "a" * 499, True),
        ("a" * 498 + "\U0001f600", "a" * 498 + "\U0001f600", False),
    ],
)
def test_truncate_description_counts_utf16_units(
    description: Optional[str], expected: Optional[str], truncated: bool
) -> None:
    """Descriptions are cut at 500 UTF-16 code units without splitting a surrogate pair."""
    assert truncate_description(description) == (expected, truncated)


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("windows", "WINDOWS"),
        ("WINDOWS", "WINDOWS"),
        ("ni-linux-rt", "NI_LINUX_RT"),
        ("NI-Linux-RT", "NI_LINUX_RT"),
        ("vxworks", None),
    ],
)
def test_destination_platform(platform: str, expected: Optional[str]) -> None:
    """Platforms map case-insensitively; unknown values are unsupported."""
    assert destination_platform(platform) == expected


@pytest.mark.parametrize(
    ("file_name", "size", "platform", "expected"),
    [
        ("a.nipkg", 1, "WINDOWS", ()),
        ("A.NIPKG", 1, "WINDOWS", ()),
        ("a.deb", 1, "WINDOWS", (PackageIssue.INCOMPATIBLE_EXTENSION,)),
        ("a.ipk", 1, "NI_LINUX_RT", ()),
        ("a.deb", 1, "NI_LINUX_RT", ()),
        ("a.nipkg", 1, "NI_LINUX_RT", (PackageIssue.INCOMPATIBLE_EXTENSION,)),
        ("a.exe", 1, None, ()),
        ("a" * 250 + ".nipkg", 1, "WINDOWS", ()),
        ("a" * 251 + ".nipkg", 1, "WINDOWS", (PackageIssue.FILE_NAME_TOO_LONG,)),
        ("a.nipkg", 10 * 1024**3 - 1, "WINDOWS", ()),
        ("a.nipkg", 10 * 1024**3, "WINDOWS", (PackageIssue.TOO_LARGE,)),
        ("a.nipkg", None, "WINDOWS", ()),
        ("", 1, None, (PackageIssue.INVALID_FILE_NAME,)),
        ("dir/a.nipkg", 1, "WINDOWS", (PackageIssue.INVALID_FILE_NAME,)),
        ("dir\\a.nipkg", 1, "WINDOWS", (PackageIssue.INVALID_FILE_NAME,)),
    ],
)
def test_package_issues(
    file_name: str,
    size: Optional[int],
    platform: Optional[str],
    expected: Tuple[PackageIssue, ...],
) -> None:
    """Each destination package constraint is reported independently."""
    assert package_issues(file_name, size, platform) == expected
