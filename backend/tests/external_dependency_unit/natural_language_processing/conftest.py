import struct

import pytest


@pytest.fixture(scope="function")
def test_embedding() -> list[float]:
    raw = [0.5, -0.5, 0.25, 0.1, -0.2, 3.4, 0.0, 1e-3]
    return [struct.unpack("<f", struct.pack("<f", v))[0] for v in raw]
