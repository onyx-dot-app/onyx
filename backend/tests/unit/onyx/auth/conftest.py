from unittest.mock import AsyncMock, MagicMock

import pytest

from onyx.auth import oauth_refresher
from onyx.db.models import OAuthAccount, User
from tests.unit.fakes import FakeCache


@pytest.fixture(autouse=True)
def oauth_refresh_cache(monkeypatch: pytest.MonkeyPatch) -> FakeCache:
    """One in-memory cache stands in for the shared refresh backoff cache."""
    cache = FakeCache()
    monkeypatch.setattr(oauth_refresher, "get_cache_backend", lambda: cache)
    return cache


@pytest.fixture
def mock_user() -> MagicMock:
    """Creates a mock User instance for testing."""
    user = MagicMock(spec=User)
    user.email = "test@example.com"
    user.id = "test-user-id"
    return user


@pytest.fixture
def mock_oauth_account() -> MagicMock:
    """Creates a mock OAuthAccount instance for testing."""
    oauth_account = MagicMock(spec=OAuthAccount)
    oauth_account.oauth_name = "google"
    oauth_account.refresh_token = "test-refresh-token"
    oauth_account.access_token = "test-access-token"
    oauth_account.expires_at = None
    return oauth_account


@pytest.fixture
def mock_user_manager() -> MagicMock:
    """Creates a mock user manager for testing."""
    user_manager = MagicMock()
    user_manager.user_db = MagicMock()
    user_manager.user_db.update_oauth_account = AsyncMock()
    user_manager.user_db.update = AsyncMock()
    return user_manager


@pytest.fixture
def mock_db_session() -> MagicMock:
    """Creates a mock database session for testing."""
    session = MagicMock()
    # `check_and_refresh_oauth_tokens` calls `await db_session.refresh(...)`
    # inside the per-user lock to re-read the latest expires_at from DB; the
    # AsyncMock here lets that await resolve without raising.
    session.refresh = AsyncMock()
    return session
