import uuid
from collections.abc import Sequence
from typing import NamedTuple

from fastapi_users.password import PasswordHelper
from pydantic import BaseModel
from sqlalchemy import Select, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, contains_eager, joinedload

from onyx.auth.api_key import (
    ApiKeyDescriptor,
    build_displayable_api_key,
    generate_api_key,
    hash_api_key,
)
from onyx.configs.constants import (
    DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN,
    DANSWER_API_KEY_PREFIX,
    DISCORD_SERVICE_API_KEY_NAME,
    UNNAMED_KEY_PLACEHOLDER,
)
from onyx.db.enums import AccountType
from onyx.db.models import ApiKey, ApiKey__Persona, Persona, User
from onyx.db.permissions import SKIP_USER_PERMISSIONS, lock_group_membership
from onyx.db.users import (
    UserDeleteCleanup,
    batch_get_user_groups,
    delete_user_from_db,
    delete_user_from_db__no_commit,
    get_user_groups,
    set_user_groups__no_commit,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.server.api_key.models import APIKeyArgs
from onyx.server.models import UserGroupInfo
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()


class ApiKeyAuthResult(NamedTuple):
    user: User
    api_key_id: int
    api_key_name: str | None
    api_key_display: str
    # The Discord bot's service key: only the bot creates an ownerless key
    # with its name, and no key can be renamed to it.
    is_discord_bot: bool
    # A key restricted to a list of agents reaches only the chat routes.
    restrict_personas: bool


class ApiKeyChatScope(BaseModel):
    """What chats a key's service account can have."""

    # None: any agent that the account can use.
    allowed_persona_ids: list[int] | None
    can_read_chat_history: bool

    @property
    def is_restricted(self) -> bool:
        """A restricted key chats only with its agents, and its turns get
        only the agent's search tool."""
        return self.allowed_persona_ids is not None

    @property
    def keeps_history_private(self) -> bool:
        """The key's chats read and leave no memories, and it cannot list or
        search them."""
        return self.is_restricted or not self.can_read_chat_history

    def allows_persona(self, persona_id: int | None) -> bool:
        return self.allowed_persona_ids is None or (
            persona_id is not None and persona_id in self.allowed_persona_ids
        )

    def check_persona(self, persona_id: int | None) -> None:
        if not self.allows_persona(persona_id):
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                f"This API key cannot use agent {persona_id}.",
            )

    def check_project(self, project_id: int | None) -> None:
        """A project's files and instructions are knowledge outside the
        key's agents, and every visitor of a shared key could read them."""
        if self.is_restricted and project_id is not None:
            raise OnyxError(
                OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
                "This API key cannot chat in a project.",
            )

    def check_message_input(self, *, overrides_model: bool, has_mentions: bool) -> None:
        """Refuse what a restricted key's message cannot carry: another model,
        or mentions of skills or deep research."""
        if not self.is_restricted:
            return
        if overrides_model:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This API key uses the agent's model; remove the model override.",
            )
        if has_mentions:
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This API key cannot use skills or deep research.",
            )


def fetch_api_key_chat_scope(db_session: Session, user: User) -> ApiKeyChatScope | None:
    """The scope of the key behind `user`, a service account; None for every
    other user. Each key has its own service account, and the key is the
    account's only credential, so the account's turns, also those that the
    server continues later, carry the key's scope."""
    if user.account_type != AccountType.SERVICE_ACCOUNT:
        return None
    api_key = db_session.scalar(select(ApiKey).where(ApiKey.user_id == user.id))
    if api_key is None:
        return None
    return ApiKeyChatScope(
        allowed_persona_ids=_allowed_persona_ids(db_session, api_key.id)
        if api_key.restrict_personas
        else None,
        can_read_chat_history=api_key.can_read_chat_history,
    )


def history_private_service_account_ids() -> Select[tuple[uuid.UUID]]:
    """The service accounts of the keys whose chats stay private, as
    `ApiKeyChatScope.keeps_history_private` decides."""
    return select(ApiKey.user_id).where(
        or_(ApiKey.restrict_personas.is_(True), ApiKey.can_read_chat_history.is_(False))
    )


def require_api_key_session(
    db_session: Session, user: User, persona_id: int, project_id: int | None
) -> None:
    """Refuse an agent or a project that the key behind `user` may not chat
    with."""
    scope = fetch_api_key_chat_scope(db_session, user)
    if scope is not None:
        scope.check_persona(persona_id)
        scope.check_project(project_id)


def require_api_key_chat_history(db_session: Session, user: User) -> None:
    """Refuse a list or search of the chats of a key without chat history."""
    scope = fetch_api_key_chat_scope(db_session, user)
    if scope is not None and not scope.can_read_chat_history:
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "This API key cannot list or search chats.",
        )


def _allowed_persona_ids(db_session: Session, api_key_id: int) -> list[int]:
    return _allowed_persona_ids_by_key(db_session, [api_key_id]).get(api_key_id, [])


def _allowed_persona_ids_by_key(
    db_session: Session, api_key_ids: Sequence[int]
) -> dict[int, list[int]]:
    """The agents of each key that has any, in one query."""
    allowed: dict[int, list[int]] = {}
    rows = db_session.execute(
        select(ApiKey__Persona.api_key_id, ApiKey__Persona.persona_id)
        .where(ApiKey__Persona.api_key_id.in_(api_key_ids))
        .order_by(ApiKey__Persona.api_key_id, ApiKey__Persona.persona_id)
    )
    for api_key_id, persona_id in rows:
        allowed.setdefault(api_key_id, []).append(persona_id)
    return allowed


def _set_allowed_personas__no_commit(
    db_session: Session, api_key: ApiKey, api_key_args: APIKeyArgs
) -> None:
    """Apply the agent and chat history settings that `api_key_args` gives.
    A setting that it leaves None keeps its value."""
    if api_key_args.can_read_chat_history is not None:
        api_key.can_read_chat_history = api_key_args.can_read_chat_history
    if api_key_args.restrict_personas is not None:
        api_key.restrict_personas = api_key_args.restrict_personas
    if api_key_args.allowed_persona_ids is not None:
        _replace_allowed_personas__no_commit(
            db_session, api_key.id, set(api_key_args.allowed_persona_ids)
        )
    if api_key.restrict_personas and not _allowed_persona_ids(db_session, api_key.id):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "A key restricted to agents needs at least one agent",
        )


def _replace_allowed_personas__no_commit(
    db_session: Session, api_key_id: int, persona_ids: set[int]
) -> None:
    # Only new agents must exist: an update that resends the list keeps an
    # agent deleted since it was allowed, which no chat can use anyway.
    added = persona_ids - set(_allowed_persona_ids(db_session, api_key_id))
    found = set(
        db_session.scalars(
            select(Persona.id).where(Persona.id.in_(added), Persona.deleted.is_(False))
        ).all()
    )
    if missing := sorted(added - found):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT, f"These agents do not exist: {missing}"
        )
    db_session.execute(
        delete(ApiKey__Persona).where(ApiKey__Persona.api_key_id == api_key_id)
    )
    db_session.add_all(
        ApiKey__Persona(api_key_id=api_key_id, persona_id=persona_id)
        for persona_id in sorted(persona_ids)
    )
    db_session.flush()


def _api_key_descriptor(
    db_session: Session,
    api_key: ApiKey,
    groups: list[UserGroupInfo],
    *,
    api_key_value: str | None = None,
    allowed_persona_ids: list[int] | None = None,
) -> ApiKeyDescriptor:
    """`allowed_persona_ids`: the key's agents when the caller loaded them;
    None reads them."""
    return ApiKeyDescriptor(
        api_key_id=api_key.id,
        api_key_display=api_key.api_key_display,
        api_key=api_key_value,
        api_key_name=api_key.name,
        user_id=api_key.user_id,
        groups=groups,
        restrict_personas=api_key.restrict_personas,
        allowed_persona_ids=allowed_persona_ids
        if allowed_persona_ids is not None
        else _allowed_persona_ids(db_session, api_key.id),
        can_read_chat_history=api_key.can_read_chat_history,
    )


def get_api_key_email_pattern() -> str:
    return DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN


def is_api_key_email_address(email: str) -> bool:
    """The address an API key's user gets (`get_api_key_fake_email`): the
    `API_KEY__` name before the last @, and the dummy domain after it. The
    domain alone also matches a person's address such as
    user@notonyxapikey.ai. Stored emails are lowercase."""
    name, _, domain = email.lower().rpartition("@")
    return name.startswith(DANSWER_API_KEY_PREFIX.lower()) and domain.endswith(
        get_api_key_email_pattern()
    )


def fetch_api_keys(db_session: Session) -> list[ApiKeyDescriptor]:
    api_keys = db_session.scalars(select(ApiKey)).unique().all()
    groups_by_user = batch_get_user_groups(
        db_session,
        [api_key.user_id for api_key in api_keys],
        include_default=True,
    )
    personas_by_key = _allowed_persona_ids_by_key(
        db_session, [api_key.id for api_key in api_keys]
    )
    return [
        _api_key_descriptor(
            db_session,
            api_key,
            [
                UserGroupInfo(id=gid, name=gname)
                for gid, gname in groups_by_user.get(api_key.user_id, [])
            ],
            allowed_persona_ids=personas_by_key.get(api_key.id, []),
        )
        for api_key in api_keys
    ]


def fetch_api_key(db_session: Session, api_key_id: int) -> ApiKeyDescriptor | None:
    api_key = db_session.scalar(select(ApiKey).where(ApiKey.id == api_key_id))
    if api_key is None:
        return None

    groups_by_user = batch_get_user_groups(
        db_session, [api_key.user_id], include_default=True
    )
    return _api_key_descriptor(
        db_session,
        api_key,
        [
            UserGroupInfo(id=gid, name=gname)
            for gid, gname in groups_by_user.get(api_key.user_id, [])
        ],
    )


async def fetch_user_for_api_key(
    hashed_api_key: str, async_db_session: AsyncSession
) -> User | None:
    """NOTE: this is async, since it's used during auth
    (which is necessarily async due to FastAPI Users)"""
    return await async_db_session.scalar(
        select(User)
        .join(ApiKey, ApiKey.user_id == User.id)
        .where(ApiKey.hashed_api_key == hashed_api_key)
    )


async def fetch_api_key_auth_result(
    hashed_api_key: str, async_db_session: AsyncSession
) -> ApiKeyAuthResult | None:
    row = (
        (
            await async_db_session.execute(
                select(ApiKey)
                .join(ApiKey.user)
                .options(contains_eager(ApiKey.user))
                .where(ApiKey.hashed_api_key == hashed_api_key)
            )
        )
        .scalars()
        .unique()
        .one_or_none()
    )
    if row is None:
        return None
    return ApiKeyAuthResult(
        user=row.user,
        api_key_id=row.id,
        api_key_name=row.name,
        api_key_display=row.api_key_display,
        is_discord_bot=row.owner_id is None
        and row.name == DISCORD_SERVICE_API_KEY_NAME,
        restrict_personas=row.restrict_personas,
    )


def get_api_key_fake_email(
    name: str,
    unique_id: str,
) -> str:
    return f"{DANSWER_API_KEY_PREFIX}{name}@{unique_id}{DANSWER_API_KEY_DUMMY_EMAIL_DOMAIN}"


def insert_api_key(
    db_session: Session, api_key_args: APIKeyArgs, user_id: uuid.UUID | None
) -> ApiKeyDescriptor:
    std_password_helper = PasswordHelper()

    tenant_id = get_current_tenant_id()

    api_key = generate_api_key(tenant_id)
    api_key_user_id = uuid.uuid4()

    display_name = api_key_args.name or UNNAMED_KEY_PLACEHOLDER
    api_key_user_row = User(
        id=api_key_user_id,
        email=get_api_key_fake_email(display_name, str(api_key_user_id)),
        hashed_password=std_password_helper.hash(std_password_helper.generate()),
        is_active=True,
        is_superuser=False,
        is_verified=True,
        account_type=AccountType.SERVICE_ACCOUNT,
    )
    db_session.add(api_key_user_row)

    api_key_row = ApiKey(
        name=api_key_args.name,
        hashed_api_key=hash_api_key(api_key),
        api_key_display=build_displayable_api_key(api_key),
        user_id=api_key_user_id,
        owner_id=user_id,
    )
    db_session.add(api_key_row)
    db_session.flush()
    _set_allowed_personas__no_commit(db_session, api_key_row, api_key_args)

    set_user_groups__no_commit(db_session, api_key_user_id, api_key_args.group_ids)

    db_session.commit()

    return _api_key_descriptor(
        db_session,
        api_key_row,
        get_user_groups(db_session, api_key_user_id, include_default=True),
        api_key_value=api_key,
    )


def update_api_key(
    db_session: Session, api_key_id: int, api_key_args: APIKeyArgs
) -> ApiKeyDescriptor:
    # Before the key row write below: a community downgrade holds this lock
    # while it deletes key rows, so a rename that wrote first would deadlock.
    lock_group_membership(db_session)
    existing_api_key = db_session.scalar(select(ApiKey).where(ApiKey.id == api_key_id))
    if existing_api_key is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND, f"API key with id {api_key_id} does not exist"
        )
    # The name identifies the Discord bot's key; see ApiKeyAuthResult.
    if api_key_args.name == DISCORD_SERVICE_API_KEY_NAME != existing_api_key.name:
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, "This API key name is reserved")

    existing_api_key.name = api_key_args.name
    api_key_user = db_session.scalar(
        select(User).where(
            User.id == existing_api_key.user_id  # ty: ignore[invalid-argument-type]
        )
    )
    if api_key_user is None:
        raise RuntimeError("API Key does not have associated user.")

    email_name = api_key_args.name or UNNAMED_KEY_PLACEHOLDER
    api_key_user.email = get_api_key_fake_email(email_name, str(api_key_user.id))

    # Replace all group memberships with the specified groups
    set_user_groups__no_commit(db_session, api_key_user.id, api_key_args.group_ids)
    _set_allowed_personas__no_commit(db_session, existing_api_key, api_key_args)

    db_session.commit()

    return _api_key_descriptor(
        db_session,
        existing_api_key,
        get_user_groups(db_session, existing_api_key.user_id, include_default=True),
    )


def regenerate_api_key(db_session: Session, api_key_id: int) -> ApiKeyDescriptor:
    """NOTE: currently, any admin can regenerate any API key."""
    existing_api_key = db_session.scalar(select(ApiKey).where(ApiKey.id == api_key_id))
    if existing_api_key is None:
        raise ValueError(f"API key with id {api_key_id} does not exist")

    api_key_user = db_session.scalar(
        select(User).where(
            User.id == existing_api_key.user_id  # ty: ignore[invalid-argument-type]
        )
    )
    if api_key_user is None:
        raise RuntimeError("API Key does not have associated user.")

    tenant_id = get_current_tenant_id()

    new_api_key = generate_api_key(tenant_id)
    existing_api_key.hashed_api_key = hash_api_key(new_api_key)
    existing_api_key.api_key_display = build_displayable_api_key(new_api_key)

    db_session.commit()

    return _api_key_descriptor(
        db_session,
        existing_api_key,
        get_user_groups(db_session, existing_api_key.user_id, include_default=True),
        api_key_value=new_api_key,
    )


def remove_api_key(db_session: Session, api_key_id: int) -> None:
    existing_api_key = db_session.scalar(select(ApiKey).where(ApiKey.id == api_key_id))
    if existing_api_key is None:
        raise ValueError(f"API key with id {api_key_id} does not exist")

    user_associated_with_key = db_session.scalar(
        select(User).where(
            User.id == existing_api_key.user_id  # ty: ignore[invalid-argument-type]
        )
    )
    if user_associated_with_key is None:
        raise ValueError(
            f"User associated with API key with id {api_key_id} does not exist. This should not happen."
        )

    db_session.delete(existing_api_key)
    # The synthetic API-key user has rows in user__user_group (and may have
    # other FK-bearing associations); route through the canonical user-delete
    # helper so all of them are cleaned up before the user row is removed.
    delete_user_from_db(user_associated_with_key, db_session)


def remove_all_api_keys__no_commit(db_session: Session) -> UserDeleteCleanup:
    """Removes every API key an admin manages, with the synthetic user behind
    it. The Discord bot's service key stays: the bot holds it in memory and
    would keep sending a dead key. The caller runs `finish_user_delete` on the
    result after the commit."""
    api_keys: Sequence[ApiKey] = (
        db_session.scalars(
            select(ApiKey)
            .options(joinedload(ApiKey.user).options(*SKIP_USER_PERMISSIONS))
            .where(
                or_(
                    ApiKey.name.is_distinct_from(DISCORD_SERVICE_API_KEY_NAME),
                    ApiKey.owner_id.is_not(None),
                )
            )
        )
        .unique()
        .all()
    )
    key_users: list[User] = [api_key.user for api_key in api_keys]
    # Keys before users: a key made through another key is owned by that key's user.
    for api_key in api_keys:
        db_session.delete(api_key)
    cleanup = UserDeleteCleanup()
    for key_user in key_users:
        user_cleanup = delete_user_from_db__no_commit(key_user, db_session)
        cleanup.file_ids += user_cleanup.file_ids
        cleanup.chat_artifact_ids += user_cleanup.chat_artifact_ids
    return cleanup
