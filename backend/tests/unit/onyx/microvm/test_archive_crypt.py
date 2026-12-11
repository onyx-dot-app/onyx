import base64
import io
import os

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from onyx.microvm.archive_crypt import (
    CHUNK_SIZE,
    HEADER_SIZE,
    MAGIC,
    SEALED_CHUNK_SIZE,
    VERSION,
    ArchiveCryptError,
    chunk_nonce,
    decrypt_archive,
)

KEY = bytes([7]) * 32
# From microvm/internal/archivecrypt (Go) with KEY.
GO_VECTORS = {
    b"": "T1hTQQE4HKmCxAS0zRvl5myIB/sSckCUWRVx5Q==",
    b"hello, archive": "T1hTQQH2jgeUI/0+mNcaaayJquKLireuhJyDVI2Ng0Zt0pMkyhha1g4O",
}


def seal(plain: bytes, key: bytes = KEY) -> bytes:
    header = MAGIC + bytes([VERSION]) + os.urandom(7)
    aead = AESGCM(key)
    chunks = [plain[i : i + CHUNK_SIZE] for i in range(0, len(plain), CHUNK_SIZE)]
    chunks = chunks or [b""]
    out = [header]
    for i, chunk in enumerate(chunks):
        nonce = chunk_nonce(header[5:], i, i == len(chunks) - 1)
        out.append(aead.encrypt(nonce, chunk, header))
    return b"".join(out)


def open_archive(data: bytes, key: bytes = KEY) -> bytes:
    out = io.BytesIO()
    decrypt_archive(io.BytesIO(data), out, key)
    return out.getvalue()


@pytest.mark.parametrize("plain", list(GO_VECTORS))
def test_opens_what_the_host_agent_sealed(plain: bytes) -> None:
    assert open_archive(base64.b64decode(GO_VECTORS[plain])) == plain


@pytest.mark.parametrize(
    "size", [0, 1, CHUNK_SIZE - 1, CHUNK_SIZE, CHUNK_SIZE + 1, 3 * CHUNK_SIZE + 77]
)
def test_round_trip_at_chunk_edges(size: int) -> None:
    plain = os.urandom(size)
    assert open_archive(seal(plain)) == plain


def test_changed_cut_moved_or_added_data_and_a_wrong_key_fail() -> None:
    sealed = seal(os.urandom(3 * CHUNK_SIZE + 100))
    header = sealed[:HEADER_SIZE]
    chunks = [
        sealed[i : i + SEALED_CHUNK_SIZE]
        for i in range(HEADER_SIZE, len(sealed), SEALED_CHUNK_SIZE)
    ]
    flipped = bytearray(sealed)
    flipped[HEADER_SIZE + 5] ^= 1
    cases = {
        "changed": bytes(flipped),
        "cut mid chunk": sealed[:-10],
        "cut at a chunk": header + b"".join(chunks[:3]),
        "reordered": header + chunks[1] + chunks[0] + b"".join(chunks[2:]),
        "data after the end": sealed + b"\x00",
        "header only": header,
        "short header": sealed[:5],
        "empty": b"",
        "other version": MAGIC + b"\x02" + sealed[5:],
    }
    for name, data in cases.items():
        try:
            open_archive(data)
        except ArchiveCryptError:
            continue
        pytest.fail(f"{name}: opened")
    with pytest.raises(ArchiveCryptError):
        open_archive(sealed, bytes(32))
