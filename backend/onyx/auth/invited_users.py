from collections.abc import Iterable
from typing import cast

from onyx.configs.constants import KV_PENDING_USERS_KEY, KV_USER_STORE_KEY
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.utils.special_types import JSON_ro


def _load(key: str) -> list[str]:
    try:
        # These lists decide who can join, so a cached copy is not good enough.
        return cast(list[str], get_kv_store().load(key, refresh_cache=True))
    except KvKeyNotFoundError:
        return []


def _add(key: str, emails: Iterable[str]) -> int:
    """Adds the addresses that the list does not have in any letter case.
    Returns the length of the list."""

    def change(stored: JSON_ro | None) -> JSON_ro:
        users = list(cast(list[str], stored or []))
        known = {user.lower() for user in users}
        for email in emails:
            if email.lower() not in known:
                known.add(email.lower())
                users.append(email)
        return users

    return len(cast(list[str], get_kv_store().update(key, change)))


def _remove(key: str, email: str) -> int:
    """Removes the address in any letter case: the store keeps an address as
    it was typed, and admission ignores its case. Returns the length of the
    list."""
    # Most callers clean up after an address that has no entry. They must not
    # wait for the list's lock, or fail when only a write fails.
    users = _load(key)
    if email.lower() not in {user.lower() for user in users}:
        return len(users)

    def change(stored: JSON_ro | None) -> JSON_ro:
        users = cast(list[str], stored or [])
        return [user for user in users if user.lower() != email.lower()]

    return len(cast(list[str], get_kv_store().update(key, change)))


def get_invited_users() -> list[str]:
    return _load(KV_USER_STORE_KEY)


def add_invited_users(emails: Iterable[str]) -> int:
    return _add(KV_USER_STORE_KEY, emails)


def remove_user_from_invited_users(email: str) -> int:
    return _remove(KV_USER_STORE_KEY, email)


def get_pending_users() -> list[str]:
    return _load(KV_PENDING_USERS_KEY)


def add_pending_user(email: str) -> int:
    return _add(KV_PENDING_USERS_KEY, [email])


def remove_pending_user(email: str) -> int:
    return _remove(KV_PENDING_USERS_KEY, email)
