"""Fixed plugin marketplace ids for access tests."""

import hashlib
from uuid import UUID

ORGANIZATION_LIBRARY_ID = UUID("00000000-0000-4000-8000-00000000011b")


def user_uploads_id(user_id: UUID | str) -> UUID:
    return UUID(hashlib.md5(f"user_uploads:{user_id}".encode()).hexdigest())
