"""A downgrade to Community switches off the paid features that act without a
request: nothing below their tier could turn them off afterwards. The database
tests roll their transaction back."""

from collections.abc import Generator
from io import BytesIO
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ee.onyx.db.community_downgrade import disable_paid_features__no_commit
from ee.onyx.server.enterprise_settings.models import EnterpriseSettings
from ee.onyx.server.enterprise_settings.store import (
    get_logo_filename,
    get_logotype_filename,
    load_analytics_script,
)
from ee.onyx.server.enterprise_settings.store import load_settings as load_branding
from ee.onyx.server.enterprise_settings.store import reset_settings as reset_branding
from ee.onyx.server.enterprise_settings.store import store_settings as store_branding
from onyx.configs.constants import (
    DEFAULT_PERSONA_ID,
    DISCORD_SERVICE_API_KEY_NAME,
    KV_CUSTOM_ANALYTICS_SCRIPT_KEY,
    FileOrigin,
    TokenRateLimitPeriod,
    TokenRateLimitScope,
)
from onyx.db.enums import (
    AccountType,
    HookFailStrategy,
    HookPoint,
    HostedPageRole,
    UserFileStatus,
)
from onyx.db.models import (
    ApiKey,
    ChatArtifact,
    ChatSession,
    Hook,
    HostedPage,
    HostedPage__User,
    HostedPage__UserGroup,
    ScimToken,
    StandardAnswer,
    TokenRateLimit,
    User,
    UserFile,
    UserGroup,
)
from onyx.file_store.file_store import FileStore, get_default_file_store
from onyx.key_value_store.factory import get_kv_store
from onyx.server.settings.store import (
    clear_chat_retention,
    load_settings,
    store_settings,
)


def _make_user(db_session: Session, account_type: AccountType) -> User:
    user = User(
        id=uuid4(),
        email=f"downgrade-{uuid4().hex[:8]}@example.com",
        hashed_password="unused",
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=account_type,
    )
    db_session.add(user)
    db_session.flush()
    return user


def _make_api_key(db_session: Session, name: str, owner: User | None) -> ApiKey:
    """A key with its own synthetic user, which owns an uploaded file."""
    key_user = _make_user(db_session, AccountType.SERVICE_ACCOUNT)
    db_session.add(
        UserFile(
            id=uuid4(),
            user_id=key_user.id,
            file_id=f"downgrade-{uuid4().hex[:8]}",
            name="upload.txt",
            file_type="text/plain",
            status=UserFileStatus.COMPLETED,
        )
    )
    api_key = ApiKey(
        name=name,
        hashed_api_key=uuid4().hex,
        api_key_display=uuid4().hex,
        user_id=key_user.id,
        owner_id=owner.id if owner else None,
    )
    db_session.add(api_key)
    db_session.flush()
    return api_key


@pytest.mark.usefixtures("tenant_context")
def test_paid_features_are_switched_off(db_session: Session) -> None:
    try:
        # Only one live hook per hook point may exist.
        db_session.execute(update(Hook).values(deleted=True))
        creator = _make_user(db_session, AccountType.STANDARD)
        hook = Hook(
            name="downgrade",
            hook_point=HookPoint.QUERY_PROCESSING,
            fail_strategy=HookFailStrategy.HARD,
            is_active=True,
        )
        standard_answer = StandardAnswer(
            keyword=f"downgrade-{uuid4().hex[:8]}",
            answer="answer",
            active=True,
            match_regex=False,
            match_any_keywords=False,
        )
        rate_limit = TokenRateLimit(
            token_budget=1,
            period=TokenRateLimitPeriod.DAILY,
            scope=TokenRateLimitScope.GLOBAL,
        )
        group = UserGroup(name=f"downgrade-{uuid4().hex[:8]}")
        db_session.add_all([hook, standard_answer, rate_limit, group])
        db_session.flush()
        group_rate_limit = TokenRateLimit(
            token_budget=1,
            period=TokenRateLimitPeriod.DAILY,
            scope=TokenRateLimitScope.USER_GROUP,
            user_group_id=group.id,
        )
        db_session.add(group_rate_limit)
        scim_token = ScimToken(
            name="downgrade",
            hashed_token=uuid4().hex,
            token_display="onyx_scim_...",
            created_by_id=creator.id,
            is_active=True,
        )
        db_session.add(scim_token)
        db_session.flush()
        key = _make_api_key(db_session, "downgrade", owner=creator)
        # Made through the first key, so that key's user owns it.
        nested_key = _make_api_key(db_session, "downgrade-nested", owner=key.user)
        discord_key = _make_api_key(
            db_session, DISCORD_SERVICE_API_KEY_NAME, owner=None
        )
        # An admin's key that only shares the bot key's name.
        namesake_key = _make_api_key(
            db_session, DISCORD_SERVICE_API_KEY_NAME, owner=creator
        )
        removed_key_ids = [key.id, nested_key.id, namesake_key.id]
        removed_user_ids = [key.user_id, nested_key.user_id, namesake_key.user_id]
        discord_key_id = discord_key.id
        rate_limit_ids = [rate_limit.id, group_rate_limit.id]
        photo_file_id = f"downgrade-photo-{uuid4().hex[:8]}"
        key.user.profile_image_file_id = photo_file_id
        # A hosted page that is shared with a user and with a group.
        chat = ChatSession(
            id=uuid4(), user_id=creator.id, persona_id=DEFAULT_PERSONA_ID
        )
        db_session.add(chat)
        db_session.flush()
        page = ChatArtifact(
            chat_session_id=chat.id, user_id=creator.id, path="/w/page.html"
        )
        db_session.add(page)
        db_session.flush()
        shared_with = _make_user(db_session, AccountType.STANDARD)
        db_session.add(HostedPage(artifact_id=page.id))
        db_session.flush()
        db_session.add_all(
            [
                HostedPage__User(
                    artifact_id=page.id,
                    user_id=shared_with.id,
                    role=HostedPageRole.VIEWER,
                ),
                HostedPage__UserGroup(
                    artifact_id=page.id,
                    user_group_id=group.id,
                    role=HostedPageRole.EDITOR,
                ),
            ]
        )
        db_session.flush()
        page_id = page.id

        cleanup = disable_paid_features__no_commit(db_session)

        # The caller deletes the removed users' files after its commit.
        assert photo_file_id in cleanup.file_ids

        db_session.expire_all()
        assert db_session.scalars(select(Hook.deleted).where(Hook.id == hook.id)).one()
        assert not db_session.scalars(
            select(Hook.is_active).where(Hook.id == hook.id)
        ).one()
        assert not db_session.scalars(
            select(StandardAnswer.active).where(StandardAnswer.id == standard_answer.id)
        ).one()
        assert not db_session.scalars(
            select(ScimToken.is_active).where(ScimToken.id == scim_token.id)
        ).one()
        assert not db_session.scalars(
            select(TokenRateLimit.id).where(TokenRateLimit.id.in_(rate_limit_ids))
        ).all()
        # The page loses its group share, and keeps its hosting and its
        # user share.
        assert not db_session.scalars(
            select(HostedPage__UserGroup.user_group_id).where(
                HostedPage__UserGroup.artifact_id == page_id
            )
        ).all()
        assert db_session.scalars(
            select(HostedPage__User.user_id).where(
                HostedPage__User.artifact_id == page_id
            )
        ).all() == [shared_with.id]
        assert db_session.get(HostedPage, page_id) is not None
        assert not db_session.scalars(
            select(ApiKey.id).where(ApiKey.id.in_(removed_key_ids))
        ).all()
        # The Discord bot keeps its service key.
        assert db_session.scalars(
            select(ApiKey.id).where(ApiKey.id == discord_key_id)
        ).all()
        assert not db_session.scalars(
            select(User.__table__.c.id).where(User.__table__.c.id.in_(removed_user_ids))
        ).all()
        assert len(
            db_session.scalars(
                select(UserFile.id).where(
                    UserFile.name == "upload.txt", UserFile.user_id.is_(None)
                )
            ).all()
        ) >= len(removed_user_ids)
    finally:
        db_session.rollback()


@pytest.fixture
def restore_settings(
    db_session: Session,  # noqa: ARG001
) -> Generator[None, None, None]:
    """The settings stores commit on their own, so put back what was there.
    Logo files are not restored: run this against a disposable file store."""
    settings = load_settings()
    branding = load_branding()
    analytics_script = load_analytics_script()
    yield
    store_settings(settings)
    store_branding(branding)
    if analytics_script is not None:
        get_kv_store().store(KV_CUSTOM_ANALYTICS_SCRIPT_KEY, analytics_script)


@pytest.mark.usefixtures("tenant_context", "restore_settings")
def test_chat_retention_is_cleared() -> None:
    settings = load_settings()
    settings.maximum_chat_retention_days = 30
    store_settings(settings)

    clear_chat_retention()

    assert load_settings().maximum_chat_retention_days is None


@pytest.mark.usefixtures("tenant_context", "restore_settings")
def test_branding_is_reset() -> None:
    store_branding(EnterpriseSettings(application_name="Acme Search"))
    get_kv_store().store(KV_CUSTOM_ANALYTICS_SCRIPT_KEY, "console.log('x')")
    file_store: FileStore = get_default_file_store()
    logo_ids: list[str] = [get_logo_filename(), get_logotype_filename()]
    for file_id in logo_ids:
        file_store.save_file(
            content=BytesIO(b"logo"),
            display_name=file_id,
            file_origin=FileOrigin.OTHER,
            file_type="image/png",
            file_id=file_id,
        )

    reset_branding()

    assert load_branding() == EnterpriseSettings()
    assert load_analytics_script() is None
    for file_id in logo_ids:
        assert not file_store.has_file(file_id, FileOrigin.OTHER, "image/png")
    reset_branding()
