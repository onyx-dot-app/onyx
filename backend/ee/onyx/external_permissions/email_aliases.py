import hashlib
import json
from typing import cast

from sqlalchemy.orm import Session

from ee.onyx.db.scim import fetch_scim_email_aliases
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError

# Never a fingerprint, so a pair marked with it reads every element on its
# next doc sync.
_FULL_RESYNC_PENDING = "full_resync_pending"


def _fingerprint(email_aliases: dict[str, str]) -> str:
    return hashlib.sha256(
        json.dumps(email_aliases, sort_keys=True).encode()
    ).hexdigest()


def _kv_key(cc_pair_id: int) -> str:
    return f"perm_sync_email_aliases_fingerprint_{cc_pair_id}"


def _synced_fingerprint(cc_pair_id: int) -> str:
    """The aliases the pair's stored permissions were last fully synced with."""
    try:
        return cast(str, get_kv_store().load(_kv_key(cc_pair_id)))
    except KvKeyNotFoundError:
        return _fingerprint({})


def mark_full_resync_pending(cc_pair_id: int) -> None:
    get_kv_store().store(_kv_key(cc_pair_id), _FULL_RESYNC_PENDING)


def email_aliases_need_full_resync(
    cc_pair_id: int, email_aliases: dict[str, str]
) -> bool:
    """A source that syncs only changes would leave unchanged elements under
    other aliases than these."""
    return _synced_fingerprint(cc_pair_id) != _fingerprint(email_aliases)


def mark_email_aliases_synced(cc_pair_id: int, email_aliases: dict[str, str]) -> None:
    get_kv_store().store(_kv_key(cc_pair_id), _fingerprint(email_aliases))


def fetch_email_aliases_for_pair(
    db_session: Session, cc_pair_id: int
) -> dict[str, str]:
    """The aliases for an indexing write of the pair's permissions. Aliases the
    pair was not last fully synced with mark it before the write, so a later
    change back cannot leave elements under them."""
    email_aliases = fetch_scim_email_aliases(db_session)
    if email_aliases and _synced_fingerprint(cc_pair_id) not in (
        _fingerprint(email_aliases),
        _FULL_RESYNC_PENDING,
    ):
        mark_full_resync_pending(cc_pair_id)
    return email_aliases


def delete_email_aliases_sync_state(cc_pair_id: int) -> None:
    try:
        get_kv_store().delete(_kv_key(cc_pair_id))
    except KvKeyNotFoundError:
        return
