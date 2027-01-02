from collections.abc import Callable

from onyx.configs.constants import FASTAPI_USERS_AUTH_COOKIE_NAME
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.http_client import client
from tests.integration.common_utils.test_models import DATestUser


def _get_auth_headers(user: DATestUser) -> tuple[dict, dict]:
    return user.headers, {
        FASTAPI_USERS_AUTH_COOKIE_NAME: user.cookies[FASTAPI_USERS_AUTH_COOKIE_NAME]
    }


def _get_me(headers: dict, cookies: dict) -> dict:
    response = client.get(f"{API_SERVER_URL}/me", headers=headers, cookies=cookies)
    response.raise_for_status()
    return response.json()


def _patch_personalization(headers: dict, cookies: dict, payload: dict) -> None:
    response = client.patch(
        f"{API_SERVER_URL}/user/personalization",
        json=payload,
        headers=headers,
        cookies=cookies,
    )
    response.raise_for_status()


def test_personalization_round_trip(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)

    # baseline should have empty personalization
    me_initial = _get_me(headers, cookies)
    assert me_initial["personalization"]["name"] == ""
    assert me_initial["personalization"]["role"] == ""
    assert me_initial["personalization"]["use_memories"] is True
    assert me_initial["personalization"]["enable_memory_tool"] is True
    assert me_initial["personalization"]["memories"] == []

    payload = {
        "name": "Jane Doe",
        "role": "Developer advocate",
        "use_memories": True,
    }

    _patch_personalization(headers, cookies, payload)

    personalization = _get_me(headers, cookies)["personalization"]
    assert personalization["name"] == payload["name"]
    assert personalization["role"] == payload["role"]
    assert personalization["use_memories"] is True
    assert personalization["memories"] == []


def test_enable_memory_tool_round_trip(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)

    me_initial = _get_me(headers, cookies)
    assert me_initial["personalization"]["enable_memory_tool"] is True

    _patch_personalization(headers, cookies, {"enable_memory_tool": False})
    me_after = _get_me(headers, cookies)
    assert me_after["personalization"]["enable_memory_tool"] is False

    _patch_personalization(headers, cookies, {"enable_memory_tool": True})
    me_reenabled = _get_me(headers, cookies)
    assert me_reenabled["personalization"]["enable_memory_tool"] is True


def test_enable_memory_tool_independent_of_use_memories(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)

    _patch_personalization(
        headers, cookies, {"use_memories": False, "enable_memory_tool": True}
    )
    me = _get_me(headers, cookies)
    assert me["personalization"]["use_memories"] is False
    assert me["personalization"]["enable_memory_tool"] is True

    _patch_personalization(
        headers, cookies, {"use_memories": True, "enable_memory_tool": False}
    )
    me = _get_me(headers, cookies)
    assert me["personalization"]["use_memories"] is True
    assert me["personalization"]["enable_memory_tool"] is False


def test_search_past_chats_is_its_own_switch(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)
    assert _get_me(headers, cookies)["personalization"]["search_past_chats"] is True

    _patch_personalization(headers, cookies, {"search_past_chats": False})
    # Changing a memory switch keeps it.
    _patch_personalization(headers, cookies, {"use_memories": False})
    personalization = _get_me(headers, cookies)["personalization"]
    assert personalization["search_past_chats"] is False
    assert personalization["use_memories"] is False
    assert personalization["enable_memory_tool"] is True


def test_preferred_name_is_separate_from_full_name(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)

    _patch_personalization(
        headers, cookies, {"name": "Jonathan Smith", "preferred_name": " Jon "}
    )
    me = _get_me(headers, cookies)
    assert me["personalization"]["name"] == "Jonathan Smith"
    assert me["personalization"]["preferred_name"] == "Jon"

    # Omitting the field keeps it; an empty string clears it.
    _patch_personalization(headers, cookies, {"role": "Engineering"})
    assert _get_me(headers, cookies)["personalization"]["preferred_name"] == "Jon"
    _patch_personalization(headers, cookies, {"preferred_name": ""})
    me = _get_me(headers, cookies)
    assert me["personalization"]["preferred_name"] == ""
    assert me["personalization"]["name"] == "Jonathan Smith"


def test_placeholder_values_are_what_the_users_chats_fill_in(
    user_factory: Callable[[], DATestUser],
) -> None:
    user = user_factory()
    headers, cookies = _get_auth_headers(user)
    _patch_personalization(
        headers,
        cookies,
        {"name": "Jonathan Smith", "preferred_name": "Jon", "role": "Engineering"},
    )

    response = client.get(
        f"{API_SERVER_URL}/user/placeholder-values", headers=headers, cookies=cookies
    )
    response.raise_for_status()

    # The addressed name: the preferred name when one is set.
    assert response.json()["values"] == {
        "email": user.email,
        "name": "Jon",
        "role": "Engineering",
    }
