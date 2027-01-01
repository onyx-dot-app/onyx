"""The bot uses the service key that the database has, not one that it remembers."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import delete
from sqlalchemy.orm import Session

from onyx.auth.api_key import hash_api_key
from onyx.db.api_key import fetch_api_key_auth_result
from onyx.db.discord_bot import (
    create_discord_bot_config,
    create_guild_config,
    delete_discord_bot_config,
    delete_discord_service_api_key,
    get_discord_service_api_key,
    get_or_create_discord_service_api_key,
)
from onyx.db.engine.async_sql_engine import get_async_session_context_manager
from onyx.db.models import DiscordGuildConfig
from onyx.onyxbot.discord.cache import DiscordCacheManager
from onyx.server.manage.discord_bot.api import (
    delete_bot_config_endpoint,
    delete_guild_request,
)
from shared_configs.contextvars import get_current_tenant_id

pytestmark = pytest.mark.asyncio(loop_scope="module")

_CACHE = "onyx.onyxbot.discord.cache"
_GUILD_ID = 111111


def _remove_discord_rows(db_session: Session) -> None:
    db_session.rollback()
    db_session.execute(delete(DiscordGuildConfig))
    delete_discord_bot_config(db_session)
    delete_discord_service_api_key(db_session)
    db_session.commit()


@pytest.fixture(autouse=True)
def clean_discord_rows(
    db_session: Session,
    tenant_context: None,  # noqa: ARG001
) -> Generator[None, None, None]:
    _remove_discord_rows(db_session)
    with patch(f"{_CACHE}.DISCORD_BOT_TOKEN", "env-token"):
        yield
    _remove_discord_rows(db_session)


def _register_guild(db_session: Session, guild_id: int) -> int:
    config = create_guild_config(db_session, f"discord_test.{guild_id}")
    config.guild_id = guild_id
    db_session.commit()
    return config.id


async def _authenticates(api_key: str | None) -> bool:
    assert api_key
    async with get_async_session_context_manager(get_current_tenant_id()) as session:
        result = await fetch_api_key_auth_result(hash_api_key(api_key), session)
    return result is not None


async def test_server_registered_after_the_last_one_was_deleted_gets_a_valid_key(
    db_session: Session,
) -> None:
    """No refresh runs between the two, so the cache still has the deleted key."""
    tenant_id = get_current_tenant_id()
    cache = DiscordCacheManager()
    config_id = _register_guild(db_session, _GUILD_ID)
    await cache.refresh_all()
    deleted_key = cache.get_api_key(tenant_id)
    assert await _authenticates(deleted_key)

    with patch("onyx.server.manage.discord_bot.api.MULTI_TENANT", True):
        delete_guild_request(config_id, MagicMock(), db_session)
    assert not await _authenticates(deleted_key)

    _register_guild(db_session, _GUILD_ID + 1)
    await cache.refresh_guild(_GUILD_ID + 1, tenant_id)
    assert await _authenticates(cache.get_api_key(tenant_id))


async def test_key_replaced_by_another_process_is_replaced_at_the_next_refresh(
    db_session: Session,
) -> None:
    tenant_id = get_current_tenant_id()
    cache = DiscordCacheManager()
    _register_guild(db_session, _GUILD_ID)
    await cache.refresh_all()

    get_or_create_discord_service_api_key(db_session, tenant_id)
    db_session.commit()
    assert not await _authenticates(cache.get_api_key(tenant_id))

    await cache.refresh_all()
    assert await _authenticates(cache.get_api_key(tenant_id))


async def test_unchanged_key_is_kept(db_session: Session) -> None:
    tenant_id = get_current_tenant_id()
    cache = DiscordCacheManager()
    _register_guild(db_session, _GUILD_ID)
    await cache.refresh_all()
    api_key = cache.get_api_key(tenant_id)

    with patch(f"{_CACHE}.get_or_create_discord_service_api_key") as create:
        await cache.refresh_all()
        await cache.refresh_guild(_GUILD_ID, tenant_id)

    create.assert_not_called()
    assert cache.get_api_key(tenant_id) == api_key
    assert await _authenticates(api_key)


async def test_deleted_bot_gets_no_new_key(db_session: Session) -> None:
    cache = DiscordCacheManager()
    _register_guild(db_session, _GUILD_ID)
    create_discord_bot_config(db_session, "token")
    db_session.commit()

    with patch(f"{_CACHE}.DISCORD_BOT_TOKEN", None):
        await cache.refresh_all()
        assert cache.get_tenant(_GUILD_ID) is not None

        delete_bot_config_endpoint(None, MagicMock(), db_session)
        await cache.refresh_all()

    assert cache.get_tenant(_GUILD_ID) is None
    db_session.expire_all()
    assert get_discord_service_api_key(db_session) is None
