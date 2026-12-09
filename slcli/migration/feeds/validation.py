"""Destination constraints for feeds and packages, shared by planning and later stages."""

import os
import re
import unicodedata
from typing import Dict, FrozenSet, Optional, Tuple

from slcli.migration.feeds.models import PackageIssue

MAX_FEED_NAME_LENGTH = 100
MAX_DESCRIPTION_UTF16_UNITS = 500
MAX_PACKAGE_FILE_NAME_LENGTH = 256
MAX_PACKAGE_SIZE_BYTES = 10 * 1024**3

PLATFORMS: Dict[str, str] = {"windows": "WINDOWS", "ni-linux-rt": "NI_LINUX_RT"}
PACKAGE_EXTENSIONS: Dict[str, FrozenSet[str]] = {
    "WINDOWS": frozenset({".nipkg"}),
    "NI_LINUX_RT": frozenset({".ipk", ".deb"}),
}

_INVALID_NAME_CHARACTER = re.compile(r"[^a-zA-Z0-9\-_\s]")
_LEADING_NON_LETTER = re.compile(r"^[^a-zA-Z]*")


def destination_feed_name(name: str) -> Optional[str]:
    """Return a destination-safe feed name, or None when the name has no ASCII letter.

    The result matches ``^[a-zA-Z][a-zA-Z0-9\\-_\\s]*$`` and has at most 100
    characters. Accented and compatibility characters fold to their ASCII base,
    leading characters before the first ASCII letter are removed, and other
    invalid characters become ``_``.
    """
    decomposed = unicodedata.normalize("NFKD", name)
    folded = "".join(c for c in decomposed if not unicodedata.combining(c))
    stripped = _LEADING_NON_LETTER.sub("", folded)
    if not stripped:
        return None
    return _INVALID_NAME_CHARACTER.sub("_", stripped)[:MAX_FEED_NAME_LENGTH]


def truncate_description(description: Optional[str]) -> Tuple[Optional[str], bool]:
    """Truncate a description to 500 UTF-16 code units without splitting a surrogate pair.

    Returns:
        The destination description and whether it was truncated.
    """
    if description is None:
        return None, False
    units = 0
    for index, character in enumerate(description):
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > MAX_DESCRIPTION_UTF16_UNITS:
            return description[:index], True
        units += width
    return description, False


def destination_platform(platform: str) -> Optional[str]:
    """Return the destination platform for an SLS platform, or None when unsupported."""
    return PLATFORMS.get(platform.lower())


def package_issues(
    file_name: str, size_bytes: Optional[int], platform: Optional[str]
) -> Tuple[PackageIssue, ...]:
    """Return the destination constraints one package fails.

    Args:
        file_name: The package file name.
        size_bytes: The package size, or None when unknown.
        platform: The destination platform; the extension isn't checked when None.
    """
    issues = []
    if platform is not None:
        extension = os.path.splitext(file_name)[1].lower()
        if extension not in PACKAGE_EXTENSIONS[platform]:
            issues.append(PackageIssue.INCOMPATIBLE_EXTENSION)
    if len(file_name) > MAX_PACKAGE_FILE_NAME_LENGTH:
        issues.append(PackageIssue.FILE_NAME_TOO_LONG)
    if size_bytes is not None and size_bytes >= MAX_PACKAGE_SIZE_BYTES:
        issues.append(PackageIssue.TOO_LARGE)
    if not file_name or "/" in file_name or "\\" in file_name:
        issues.append(PackageIssue.INVALID_FILE_NAME)
    return tuple(issues)
