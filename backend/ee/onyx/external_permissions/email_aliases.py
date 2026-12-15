import hashlib
import json
from typing import cast

from sqlalchemy.orm import Session

from ee.onyx.db.scim import fetch_scim_email_aliases
from onyx.db.connector_credential_pair import get_connector_credential_pair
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
    """Fingerprint of the last fully synced aliases, or the pending mark. A pair
    without a key stores its permissions without aliases."""
    try:
        return cast(str, get_kv_store().load(_kv_key(cc_pair_id)))
    except KvKeyNotFoundError:
        return _fingerprint({})


def mark_full_resync_pending(cc_pair_id: int) -> None:
    get_kv_store().store(_kv_key(cc_pair_id), _FULL_RESYNC_PENDING)


def email_aliases_need_full_resync(
    cc_pair_id: int, email_aliases: dict[str, str]
) -> bool:
    """An incremental source does not rewrite unchanged elements, so they keep
    the aliases of the last full sync."""
    return _synced_fingerprint(cc_pair_id) != _fingerprint(email_aliases)


def mark_email_aliases_synced(cc_pair_id: int, email_aliases: dict[str, str]) -> None:
    get_kv_store().store(_kv_key(cc_pair_id), _fingerprint(email_aliases))


def fetch_email_aliases_for_indexing_write(
    db_session: Session, connector_id: int, credential_id: int
) -> dict[str, str]:
    """Aliases the pair was not last fully synced with mark it before the
    write, so a later change back cannot leave elements under them."""
    cc_pair = get_connector_credential_pair(db_session, connector_id, credential_id)
    if cc_pair is None or not cc_pair.access_type.is_perm_synced():
        return {}
    email_aliases = fetch_scim_email_aliases(db_session)
    if _synced_fingerprint(cc_pair.id) not in (
        _fingerprint(email_aliases),
        _FULL_RESYNC_PENDING,
    ):
        mark_full_resync_pending(cc_pair.id)
    return email_aliases


def delete_email_aliases_sync_state(cc_pair_id: int) -> None:
    try:
        get_kv_store().delete(_kv_key(cc_pair_id))
    except KvKeyNotFoundError:
        return
