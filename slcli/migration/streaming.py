"""Streamed request and response bodies shared by migration transfers."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Mapping, Optional, Union

import requests
from urllib3.fields import RequestField

CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class FileContent:
    """Streamed file bytes and their length, when the server reported it."""

    chunks: Iterable[bytes]
    length: Optional[int] = None


class SizedBody:
    """An iterable request body whose length lets requests send Content-Length."""

    def __init__(self, parts: Iterable[bytes], length: int) -> None:
        """Wrap streamed parts whose total length is known in advance."""
        self._parts = parts
        self._length = length

    def __iter__(self) -> Iterator[bytes]:
        """Yield the body parts."""
        return iter(self._parts)

    def __len__(self) -> int:
        """Return the total body length in bytes."""
        return self._length


def multipart_body(
    boundary: str,
    fields: Mapping[str, str],
    filename: str,
    content: FileContent,
    field_name: str = "file",
) -> Union[SizedBody, Iterator[bytes]]:
    """Stream form fields followed by the file part, without buffering the file.

    Args:
        boundary: Multipart boundary, also sent in the ``Content-Type`` header.
        fields: Form fields that precede the file part.
        filename: File name in the file part's ``Content-Disposition``.
        content: The streamed file bytes.
        field_name: Form field name of the file part.

    Returns:
        A sized body when the content length is known, so requests sends
        ``Content-Length``; otherwise an unsized iterator.
    """
    preamble = b""
    for name, value in fields.items():
        field = RequestField(name=name, data=value)
        field.make_multipart()
        preamble += f"--{boundary}\r\n{field.render_headers()}{value}\r\n".encode("utf-8")
    file_field = RequestField(name=field_name, data=b"", filename=filename)
    file_field.make_multipart(content_type="application/octet-stream")
    preamble += f"--{boundary}\r\n{file_field.render_headers()}".encode("utf-8")
    epilogue = f"\r\n--{boundary}--\r\n".encode("utf-8")

    def parts() -> Iterator[bytes]:
        yield preamble
        yield from content.chunks
        yield epilogue

    if content.length is None:
        return parts()
    return SizedBody(parts(), len(preamble) + content.length + len(epilogue))


def content_length(response: requests.Response) -> Optional[int]:
    """Return the length of the bytes ``iter_content`` yields, when known."""
    # iter_content decodes compressed bodies, so an encoded Content-Length would be wrong.
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        return None
    value = response.headers.get("Content-Length", "")
    return int(value) if value.isdigit() else None
