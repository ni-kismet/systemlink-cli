"""Bound repeated unverified TLS warnings during migration."""

import re
import threading
import warnings
from collections.abc import Generator
from contextlib import contextmanager
from typing import Optional, TextIO, Union

from urllib3.exceptions import InsecureRequestWarning

_INSECURE_HOST = re.compile(r"^Unverified HTTPS request is being made to host '([^']+)'\.")


@contextmanager
def bounded_tls_warnings() -> Generator[None, None, None]:
    """Display at most one urllib3 unverified-request warning per host."""
    seen: set[str] = set()
    lock = threading.Lock()
    with warnings.catch_warnings():
        original_showwarning = warnings.showwarning

        def showwarning(
            message: Union[Warning, str],
            category: type[Warning],
            filename: str,
            lineno: int,
            file: Optional[TextIO] = None,
            line: Optional[str] = None,
        ) -> None:
            match = (
                _INSECURE_HOST.match(str(message))
                if issubclass(category, InsecureRequestWarning)
                else None
            )
            if match:
                with lock:
                    host = match.group(1).lower()
                    if host in seen:
                        return
                    seen.add(host)
            original_showwarning(message, category, filename, lineno, file, line)

        warnings.showwarning = showwarning
        yield
