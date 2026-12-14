from uuid import UUID


def parse_uuid(text: str) -> UUID | None:
    """`text` as a UUID, or None when it is not one."""
    try:
        return UUID(text)
    except ValueError:
        return None
