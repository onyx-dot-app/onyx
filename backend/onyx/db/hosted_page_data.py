import json
import re
from datetime import datetime, timezone
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from onyx.db.models import HostedPage, HostedPageData
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.query_and_chat.models import (
    HostedPageDataEntry,
    HostedPageDataValue,
)

# All the values of one page, as the bytes of their JSON text.
HOSTED_PAGE_DATA_MAX_BYTES = 100 * 1024 * 1024
# A write and a read hold one value in memory, as the page route holds a page.
HOSTED_PAGE_DATA_VALUE_MAX_BYTES = 5 * 1024 * 1024
# The list of a page's names is one response.
HOSTED_PAGE_DATA_MAX_NAMES = 1000
# Lists and objects inside one another, in one value.
HOSTED_PAGE_DATA_MAX_DEPTH = 64
# A name is one path segment of the value's route, and never "." or "..".
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
HOSTED_PAGE_DATA_NAME_RULE = (
    "A name has 1 to 128 characters: letters, digits and . _ : - after a "
    "first letter or digit."
)


def get_page_data_entries(
    db_session: Session, artifact_id: UUID
) -> list[HostedPageDataEntry]:
    """Every saved value of the page by name, without the values."""
    rows = db_session.execute(
        select(
            HostedPageData.name,
            HostedPageData.revision,
            HostedPageData.size_bytes,
            HostedPageData.updated_at,
        )
        .where(HostedPageData.artifact_id == artifact_id)
        .order_by(HostedPageData.name)
    )
    return [
        HostedPageDataEntry(
            name=row.name,
            revision=row.revision,
            size=row.size_bytes,
            updated_at=row.updated_at,
        )
        for row in rows
    ]


def get_page_data_value(
    db_session: Session, artifact_id: UUID, name: str
) -> HostedPageDataValue | None:
    row = db_session.execute(
        select(
            HostedPageData.value,
            HostedPageData.revision,
            HostedPageData.size_bytes,
            HostedPageData.updated_at,
        ).where(HostedPageData.artifact_id == artifact_id, HostedPageData.name == name)
    ).one_or_none()
    if row is None:
        return None
    return HostedPageDataValue(
        name=name,
        value=json.loads(row.value),
        revision=row.revision,
        size=row.size_bytes,
        updated_at=row.updated_at,
    )


def _next_data_revision__no_commit(db_session: Session, artifact_id: UUID) -> int:
    """The revision of the change that this transaction makes to the page's
    saved data. It locks the page's row, so the changes of one page run one
    at a time. NOT_FOUND for an artifact that is not a hosted page."""
    revision = db_session.scalar(
        update(HostedPage)
        .where(HostedPage.artifact_id == artifact_id)
        .values(data_revision=HostedPage.data_revision + 1)
        .returning(HostedPage.data_revision)
    )
    if revision is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Artifact not found")
    return revision


def _current_revision(db_session: Session, artifact_id: UUID, name: str) -> int | None:
    return db_session.scalar(
        select(HostedPageData.revision).where(
            HostedPageData.artifact_id == artifact_id, HostedPageData.name == name
        )
    )


def _stale(name: str, current: int | None, named: int | None) -> OnyxError:
    if current is None:
        detail = f'"{name}" has no saved value now.'
    elif named is None:
        detail = f'"{name}" already has a saved value, at revision {current}.'
    else:
        detail = (
            f'"{name}" changed after revision {named}. It is at revision {current} now.'
        )
    return OnyxError(OnyxErrorCode.CONFLICT, detail)


def is_deeper_than(value: JsonValue, depth: int) -> bool:
    """Whether lists and objects sit more than `depth` levels inside one
    another in the value."""
    level = [value]
    for _ in range(depth):
        inside: list[JsonValue] = []
        for item in level:
            if isinstance(item, dict):
                inside.extend(item.values())
            elif isinstance(item, list):
                inside.extend(item)
        level = inside
    return any(isinstance(item, dict | list) for item in level)


def write_page_data__no_commit(
    db_session: Session,
    artifact_id: UUID,
    name: str,
    value: JsonValue,
    *,
    revision: int | None,
    user_id: UUID,
) -> HostedPageDataEntry:
    """Saves `value` as the hosted page's value `name`. `revision` is the
    revision that the writer read, None for a new name: CONFLICT when the
    value has another one now. The caller checks that the user may write."""
    if _NAME.fullmatch(name) is None:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, HOSTED_PAGE_DATA_NAME_RULE)
    if is_deeper_than(value, HOSTED_PAGE_DATA_MAX_DEPTH):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A saved value can have at most "
            f"{HOSTED_PAGE_DATA_MAX_DEPTH} levels of lists and objects.",
        )
    try:
        text = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        size = len(text.encode())
    # NaN, an infinity, or text that is not Unicode.
    except ValueError as error:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, "A saved value must be valid JSON."
        ) from error
    if size > HOSTED_PAGE_DATA_VALUE_MAX_BYTES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            "A saved value can have at most "
            f"{HOSTED_PAGE_DATA_VALUE_MAX_BYTES >> 20} MiB.",
        )
    new_revision = _next_data_revision__no_commit(db_session, artifact_id)
    current = _current_revision(db_session, artifact_id, name)
    if current != revision:
        raise _stale(name, current, revision)
    other_bytes, other_names = db_session.execute(
        select(
            func.coalesce(func.sum(HostedPageData.size_bytes), 0), func.count()
        ).where(HostedPageData.artifact_id == artifact_id, HostedPageData.name != name)
    ).one()
    if current is None and other_names >= HOSTED_PAGE_DATA_MAX_NAMES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            f"An artifact can have at most {HOSTED_PAGE_DATA_MAX_NAMES} saved values.",
        )
    if other_bytes + size > HOSTED_PAGE_DATA_MAX_BYTES:
        raise OnyxError(
            OnyxErrorCode.PAYLOAD_TOO_LARGE,
            "An artifact's saved data can have at most "
            f"{HOSTED_PAGE_DATA_MAX_BYTES >> 20} MiB.",
        )
    now = datetime.now(timezone.utc)
    written = {
        "value": text,
        "size_bytes": size,
        "revision": new_revision,
        "updated_by": user_id,
        "updated_at": now,
    }
    db_session.execute(
        insert(HostedPageData)
        .values(artifact_id=artifact_id, name=name, **written)
        .on_conflict_do_update(
            index_elements=[HostedPageData.artifact_id, HostedPageData.name],
            set_=written,
        )
    )
    return HostedPageDataEntry(
        name=name, revision=new_revision, size=size, updated_at=now
    )


def delete_page_data__no_commit(
    db_session: Session, artifact_id: UUID, name: str, *, revision: int
) -> None:
    """Deletes the hosted page's value `name`. `revision` is the revision
    that the caller read: CONFLICT when the value has another one now. A
    name with no value stays so. The caller checks that the user may write."""
    _next_data_revision__no_commit(db_session, artifact_id)
    current = _current_revision(db_session, artifact_id, name)
    if current is None:
        return
    if current != revision:
        raise _stale(name, current, revision)
    db_session.execute(
        delete(HostedPageData).where(
            HostedPageData.artifact_id == artifact_id, HostedPageData.name == name
        )
    )
