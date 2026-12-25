"""The response for the bytes of an open file."""

import os
from collections.abc import Iterator, Mapping
from typing import IO

from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

FILE_RESPONSE_CHUNK_BYTES = 256 * 1024


def _read_chunks(file: IO[bytes]) -> Iterator[bytes]:
    while chunk := file.read(FILE_RESPONSE_CHUNK_BYTES):
        yield chunk


class OpenFileResponse(StreamingResponse):
    """Sends `file`, which must be seekable, from its current position, and
    then closes it, also when the client disconnects.

    Do not give a file object to a plain `StreamingResponse`: it iterates the
    file by line, and each line costs one thread hop. In binary data a line is
    about 256 bytes."""

    def __init__(
        self, file: IO[bytes], *, media_type: str, headers: Mapping[str, str]
    ) -> None:
        self._file = file
        start = file.tell()
        file.seek(0, os.SEEK_END)
        size = file.tell() - start
        file.seek(start)
        super().__init__(
            _read_chunks(file),
            media_type=media_type,
            headers={**headers, "Content-Length": str(size)},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # A `finally` in the generator does not run when the client leaves
        # before the first read.
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._file.close()
