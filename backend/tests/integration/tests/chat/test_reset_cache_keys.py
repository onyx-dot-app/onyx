import pytest

from onyx.cache.factory import get_cache_backend
from onyx.chat.run_store import request_response_stop
from onyx.key_value_store.factory import get_kv_store
from onyx.key_value_store.interface import KvKeyNotFoundError
from onyx.key_value_store.store import REDIS_KEY_PREFIX
from tests.integration.common_utils.constants import ADMIN_USER_NAME, API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.reset import reset_all


def test_a_reset_empties_the_cache_of_the_old_database() -> None:
    """Database IDs and rows start again after a reset, so the cache keeps
    nothing of the old database: the Stop request of an old response and a
    cached value of a row that is gone. Sign-in still works."""
    cache = get_cache_backend()
    request_response_stop(cache, 1)
    cache.set(REDIS_KEY_PREFIX + "reset_probe", '"old"')

    reset_all()

    assert not cache.exists("chat_response_stop:1")
    with pytest.raises(KvKeyNotFoundError):
        get_kv_store().load("reset_probe")
    admin = UserManager.create(name=ADMIN_USER_NAME)
    client.get(
        f"{API_SERVER_URL}/me", headers=admin.headers, cookies=admin.cookies
    ).raise_for_status()
