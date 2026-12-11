"""Writes and reads a session archive in the format of the host agent
(microvm/internal/archivecrypt). Format: a 12-byte header (b"OXSA", version
1, a random 7-byte nonce prefix), then AES-256-GCM chunks of 64 KiB plaintext
with a 16-byte tag each. The last chunk holds 0 to 64 KiB and is always
there. The nonce of chunk i is the prefix, i as a big-endian uint32 and 1 for
the last chunk (0 for the others). The header is the additional data."""

import secrets
from typing import IO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"OXSA"
VERSION = 1
HEADER_SIZE = 12
CHUNK_SIZE = 64 << 10
TAG_SIZE = 16
SEALED_CHUNK_SIZE = CHUNK_SIZE + TAG_SIZE
DATA_KEY_BYTES = 32


class ArchiveCryptError(ValueError):
    """The data is not a complete archive sealed with this key."""


def chunk_nonce(prefix: bytes, index: int, final: bool) -> bytes:
    if index >= 1 << 32:
        raise ArchiveCryptError("too many chunks")
    return prefix + index.to_bytes(4, "big") + (b"\x01" if final else b"\x00")


def new_data_key() -> bytes:
    return secrets.token_bytes(DATA_KEY_BYTES)


def _read_full(src: IO[bytes], n: int) -> bytes:
    parts: list[bytes] = []
    while n > 0:
        part = src.read(n)
        if not part:
            break
        parts.append(part)
        n -= len(part)
    return b"".join(parts)


def encrypt_archive(src: IO[bytes], dst: IO[bytes], key: bytes) -> None:
    header = MAGIC + bytes([VERSION]) + secrets.token_bytes(HEADER_SIZE - 5)
    aead = AESGCM(key)
    dst.write(header)
    chunk, index = _read_full(src, CHUNK_SIZE), 0
    while True:
        following = _read_full(src, CHUNK_SIZE)
        final = not following
        dst.write(aead.encrypt(chunk_nonce(header[5:], index, final), chunk, header))
        if final:
            return
        chunk, index = following, index + 1


def decrypt_archive(src: IO[bytes], dst: IO[bytes], key: bytes) -> None:
    """Write the plaintext of `src` to `dst`. Raises ArchiveCryptError for a
    wrong key and for changed, missing, moved, added or cut chunks."""
    header = _read_full(src, HEADER_SIZE)
    if len(header) != HEADER_SIZE or header[:4] != MAGIC or header[4] != VERSION:
        raise ArchiveCryptError("not an encrypted session archive")
    aead = AESGCM(key)
    prefix = header[5:]
    chunk = _read_full(src, SEALED_CHUNK_SIZE)
    index = 0
    while True:
        following = _read_full(src, SEALED_CHUNK_SIZE)
        final = not following
        if len(chunk) < TAG_SIZE or (not final and len(chunk) != SEALED_CHUNK_SIZE):
            raise ArchiveCryptError("the archive is cut")
        try:
            dst.write(aead.decrypt(chunk_nonce(prefix, index, final), chunk, header))
        except InvalidTag as e:
            raise ArchiveCryptError("the archive does not open with this key") from e
        if final:
            return
        chunk = following
        index += 1
