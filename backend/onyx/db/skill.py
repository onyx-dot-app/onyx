"""DB operations for skills.

A built-in skill is a ``skill`` row with ``built_in_skill_id`` set. Every user
gets it, subject to its availability and the app-skill rule
(``onyx.db.app_skill``). A custom skill is a plugin (``onyx.db.plugin``) whose
version holds one skill at the bundle root. Its id is the plugin id. Old custom
``skill`` rows stay in the database for a rollback; no code reads them.

Management authorization:
- ``fetch_skill`` and ``list_skills`` are the view policy: visible plugins,
  and every skill for an organization-wide skill manager.
- ``fetch_editable_skill`` is the mutation policy. It returns only plugins the
  user can modify.

Runtime selection is deliberately separate from authorization. It applies
visibility without an admin bypass, user enablement, validity and built-in
availability.

Access writes (shares, publishing, the install setting) go through
``onyx.db.plugin.apply_plugin_access_change__no_commit``. A bundle change adds
a plugin version and never deletes the previous bundle. Publishing is one-way,
and there is no organization-wide edit.

Mutation helpers do not commit unless their docstring explicitly says otherwise.
Callers normally control the transaction boundary so multi-step operations can
roll back atomically.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    and_,
    delete,
    exists,
    func,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql.elements import KeyedColumnElement

from onyx.auth.permissions import has_global_permission
from onyx.configs.constants import NotificationType
from onyx.db.app_skill import built_in_app_skills
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import (
    AccountType,
    MarketplaceKind,
    Permission,
    PluginHooksPolicy,
    PluginInstallationPolicy,
    PluginReviewStatus,
    SkillSharePermission,
)
from onyx.db.models import (
    Marketplace,
    Plugin,
    Plugin__UserGroup,
    PluginReviewRequest,
    PluginSkill,
    PluginVersion,
    Skill,
    User,
)
from onyx.db.notification import create_notification
from onyx.db.plugin import (
    NameClashAction,
    PluginAccessChange,
    PluginAccessMode,
    PluginGroupGrant,
    PluginGroupSetting,
    PluginUserGrant,
    add_plugin_version__no_commit,
    apply_plugin_access_change__no_commit,
    check_base_version,
    create_plugin__no_commit,
    end_pending_review__no_commit,
    get_plugin_version,
    get_versions_hooks,
    is_personal_synced,
    is_skill_version,
    is_synced,
    private_plugins_blocking_user_delete,
    publish_or_request_review__no_commit,
    publish_version__no_commit,
    refuse_if_synced,
    set_plugin_preferences__no_commit,
    transfer_plugin__no_commit,
    version_is_skill,
)
from onyx.db.plugin_access import (
    UserPluginState,
    holds_one_root_skill,
    load_user_plugin_states,
    not_others_personal_marketplace,
    plugin_editable_by_user,
    plugin_required_for_anyone,
    visible_plugin_ids,
)
from onyx.db.skill_limit import check_skill_limit, lock_user_skill_preferences
from onyx.db.skill_models import (
    PluginRename,
    PrivatePluginsTransfer,
    SkillReviewDeniedNotificationData,
)
from onyx.db.users import fetch_user_by_id
from onyx.db.utils import UNSET, UnsetType, is_fk_violation
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.file_store.file_store import get_default_file_store
from onyx.server.settings.store import load_settings
from onyx.skills.built_in import (
    BUILT_IN_SKILLS,
    CHAT_BUILT_IN_SKILL_IDS,
    EXTERNAL_APP_SKILL_ID_TO_APP_TYPE,
    RETIRED_BUILT_IN_SKILL_IDS,
    BuiltInSkillDefinition,
)
from onyx.skills.ingest import IngestedBundle
from onyx.skills.models import (
    ChatSkill,
    CustomSkillNames,
    PluginFileEntry,
    PluginVersionContent,
    SkillUsage,
)
from onyx.skills.naming import (
    built_in_skill_address,
    name_custom_skills,
)
from onyx.skills.validation import validate_stored_custom_skill
from onyx.utils.logger import setup_logger

logger = setup_logger()

type StoredSkill = Skill | Plugin


class SkillValidityUpdate(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    skill_id: UUID
    bundle_file_id: str | None
    is_valid: bool


class RuntimeSkillVersion(BaseModel):
    """The plugin version a user runs (``version_user_runs``)."""

    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    id: UUID
    bundle_file_id: str | None
    is_valid: bool | None


class RuntimeSkillFolder(BaseModel):
    """One skill of a plugin version: its path in the bundle ("" for a
    standalone skill) and its name (``onyx.skills.naming``)."""

    model_config = ConfigDict(strict=True, frozen=True)

    path: str
    name: str


class RuntimeSkill(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    id: UUID
    built_in_skill_id: str | None = None
    name: str
    folders: tuple[RuntimeSkillFolder, ...]
    version: RuntimeSkillVersion | None = None
    # Recorded size of the version; None for a built-in or a version with no
    # recorded size.
    usage: SkillUsage | None = None
    # The external app whose settings render an app built-in; None otherwise.
    external_app_id: int | None = None


class SkillUserState(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    enabled: bool
    can_toggle: bool
    required: bool = False
    # The plugin is on, but the hooks of its newer version do not run for
    # this share recipient until they turn it on again.
    hooks_paused: bool = False


def is_published(plugin: Plugin, db_session: Session) -> bool:
    """Published means: in the Organization library."""
    return (
        db_session.scalar(
            select(Marketplace.kind).where(Marketplace.id == plugin.marketplace_id)
        )
        == MarketplaceKind.ORGANIZATION_LIBRARY
    )


class _UserSkillSelection(BaseModel):
    """The custom skills one user can see, their choices, and the names of
    the skills that can run (``onyx.skills.naming``)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    states: dict[UUID, UserPluginState]
    names: CustomSkillNames
    built_ins: list[RuntimeSkill]
    built_in_app_skills: dict[str, int]

    def enabled(self, skill_id: UUID) -> bool:
        state = self.states.get(skill_id)
        return state is not None and state.enabled

    def loaded(self) -> list[UserPluginState]:
        """The plugins the sandbox gets: they can run and at least one of
        their skills has a name."""
        return [
            state
            for state in self.states.values()
            if any(
                (state.plugin_id, path) in self.names.addresses
                for path in state.skill_paths
            )
        ]


def _user_skill_selection(
    user: User,
    db_session: Session,
    states: dict[UUID, UserPluginState] | None = None,
) -> _UserSkillSelection:
    """``states`` are the user's plugin states when the caller already loaded
    them."""
    if states is None:
        states = {
            state.plugin_id: state
            for state in load_user_plugin_states([user.id], db_session)
        }
    app_skills = built_in_app_skills(user.id, db_session)
    return _UserSkillSelection(
        states=states,
        names=name_custom_skills(states.values()),
        built_ins=_runtime_built_in_skills(app_skills, db_session),
        built_in_app_skills=app_skills,
    )


def _built_in_skill_select(
    db_session: Session, *, include_unavailable: bool
) -> Select[tuple[Skill]]:
    """Built-in rows by name. ``include_unavailable`` keeps built-ins whose
    codified ``is_available(db)`` returns False (admins see all rows)."""
    stmt = (
        select(Skill)
        .where(
            Skill.built_in_skill_id.is_not(None),
            Skill.built_in_skill_id.notin_(RETIRED_BUILT_IN_SKILL_IDS),
        )
        .order_by(Skill.name, Skill.id)
    )
    if include_unavailable:
        return stmt
    unavailable = [
        d.built_in_skill_id
        for d in BUILT_IN_SKILLS.values()
        if not d.is_available(db_session)
    ]
    if not unavailable:
        return stmt
    return stmt.where(Skill.built_in_skill_id.notin_(unavailable))


def _visible_custom_skill_select(user: User) -> Select[tuple[Plugin]]:
    stmt = select(Plugin)
    if has_global_permission(user, Permission.MANAGE_PLUGINS):
        stmt = stmt.where(not_others_personal_marketplace(user))
    else:
        stmt = stmt.where(Plugin.id.in_(visible_plugin_ids(user.id)))
    return stmt.order_by(Plugin.name, Plugin.id)


def get_group_ids_for_skill(skill_id: UUID, db_session: Session) -> list[int]:
    """Group ids a skill is shared with — the scope input for GATE 2 checks.
    Only group rows with a permission are shares."""
    return list(
        db_session.scalars(
            select(Plugin__UserGroup.user_group_id).where(
                Plugin__UserGroup.plugin_id == skill_id,
                Plugin__UserGroup.permission.is_not(None),
            )
        )
    )


def list_skills(*, db_session: Session, user: User) -> list[StoredSkill]:
    """The skills the user can view: built-ins, then custom skills, each by
    name."""
    built_ins = db_session.scalars(
        _built_in_skill_select(
            db_session,
            include_unavailable=has_global_permission(user, Permission.MANAGE_PLUGINS),
        )
    ).all()
    customs = db_session.scalars(_visible_custom_skill_select(user)).all()
    return [*built_ins, *customs]


def _built_in_skill_folders(
    definition: BuiltInSkillDefinition,
) -> tuple[RuntimeSkillFolder, ...]:
    return tuple(
        RuntimeSkillFolder(
            path=skill.path,
            name=built_in_skill_address(
                definition.built_in_skill_id, skill.path, skill.name
            ).name,
        )
        for skill in definition.skills
    )


def _runtime_built_in_skills(
    app_skills: Mapping[str, int], db_session: Session
) -> list[RuntimeSkill]:
    """The available built-in skills. An app built-in only when it is in
    ``app_skills``."""
    runtime: list[RuntimeSkill] = []
    for skill in db_session.scalars(
        _built_in_skill_select(db_session, include_unavailable=False)
    ):
        built_in_skill_id = skill.built_in_skill_id or ""
        if (
            built_in_skill_id in EXTERNAL_APP_SKILL_ID_TO_APP_TYPE
            and built_in_skill_id not in app_skills
        ):
            continue
        definition = BUILT_IN_SKILLS.get(built_in_skill_id)
        runtime.append(
            RuntimeSkill(
                id=skill.id,
                built_in_skill_id=built_in_skill_id,
                name=skill.name,
                folders=_built_in_skill_folders(definition)
                if definition is not None
                else (),
                external_app_id=app_skills.get(built_in_skill_id),
            )
        )
    return runtime


def list_runtime_skills_for_user(
    *,
    db_session: Session,
    user: User,
) -> list[RuntimeSkill]:
    """The user's sandbox skills in the run-time keep order: built-ins, then
    the custom skills that load, by ``UserPluginState.keep_key``. Each custom
    skill has the plugin version the user runs and only the skills that have
    a name.

    Each standalone version that was never validated is validated first and
    the result recorded, so an invalid one takes no name and leaves its name
    to the skills that load."""
    states = {
        state.plugin_id: state
        for state in load_user_plugin_states([user.id], db_session)
    }
    unvalidated = [
        state
        for state in states.values()
        if state.can_run
        and state.version_is_valid is None
        and is_skill_version(state.skill_paths)
    ]
    if unvalidated:
        file_store = get_default_file_store()
        validity_updates: list[SkillValidityUpdate] = []
        for state in unvalidated:
            is_valid = validate_stored_custom_skill(
                state.plugin_name, state.bundle_file_id, file_store
            ).is_valid
            if is_valid is None:
                continue
            validity_updates.append(
                SkillValidityUpdate(
                    skill_id=state.plugin_id,
                    bundle_file_id=state.bundle_file_id,
                    is_valid=is_valid,
                )
            )
            states[state.plugin_id] = state.model_copy(
                update={
                    "version_is_valid": is_valid,
                    "can_run": is_valid,
                }
            )
        try:
            persist_skill_validity(validity_updates)
        except Exception:
            logger.exception("Failed to persist skill validity classifications")
    selection = _user_skill_selection(user, db_session, states)
    addresses = selection.names.addresses
    kept = sorted(selection.loaded(), key=lambda state: state.keep_key)
    return selection.built_ins + [
        RuntimeSkill(
            id=state.plugin_id,
            name=state.plugin_name,
            folders=tuple(
                RuntimeSkillFolder(
                    path=path, name=addresses[(state.plugin_id, path)].name
                )
                for path in state.skill_paths
                if (state.plugin_id, path) in addresses
            ),
            version=RuntimeSkillVersion(
                id=state.version_id,
                bundle_file_id=state.bundle_file_id,
                is_valid=state.version_is_valid,
            ),
            usage=state.usage,
        )
        for state in kept
    ]


def list_chat_built_in_skills(db_session: Session) -> list[RuntimeSkill]:
    """The available built-ins that chat shows and that load_skill copies
    into the VM. They do not depend on the user."""
    return [
        RuntimeSkill(
            id=row.id,
            built_in_skill_id=row.built_in_skill_id,
            name=row.name,
            folders=_built_in_skill_folders(
                BUILT_IN_SKILLS[row.built_in_skill_id or ""]
            ),
        )
        for row in db_session.scalars(
            _built_in_skill_select(db_session, include_unavailable=False).where(
                Skill.built_in_skill_id.in_(CHAT_BUILT_IN_SKILL_IDS)
            )
        )
    ]


def list_chat_skills(
    db_session: Session, user: User, *, with_sandbox: bool
) -> list[ChatSkill]:
    """Built-ins only ``with_sandbox``: when the turn has the sandbox tools."""
    if user.is_anonymous:
        return []
    selection = _user_skill_selection(user, db_session)
    skills: list[ChatSkill] = []
    for built_in in list_chat_built_in_skills(db_session) if with_sandbox else ():
        built_in_skill_id = built_in.built_in_skill_id or ""
        for plugin_skill in BUILT_IN_SKILLS[built_in_skill_id].skills:
            address = built_in_skill_address(
                built_in_skill_id, plugin_skill.path, plugin_skill.name
            )
            skills.append(
                ChatSkill(
                    name=address.name,
                    folder=address.folder,
                    description=plugin_skill.description,
                    version_id=built_in.id,
                    path=plugin_skill.path,
                    built_in_skill_id=built_in_skill_id,
                )
            )
    plugin_by_version = {
        state.version_id: state.plugin_id for state in selection.loaded()
    }
    if plugin_by_version:
        for version_id, path, description, short_description in db_session.execute(
            select(
                PluginSkill.plugin_version_id,
                PluginSkill.path,
                PluginSkill.frontmatter["description"].astext,
                PluginSkill.frontmatter[("metadata", "short-description")].astext,
            ).where(PluginSkill.plugin_version_id.in_(list(plugin_by_version)))
        ):
            plugin_id = plugin_by_version[version_id]
            address = selection.names.addresses.get((plugin_id, path))
            if address is None:
                continue
            skills.append(
                ChatSkill(
                    name=address.name,
                    folder=address.folder,
                    source=address.source,
                    description=description,
                    short_description=short_description,
                    version_id=version_id,
                    path=path,
                    plugin_id=plugin_id,
                )
            )
    return sorted(skills, key=lambda skill: skill.name)


def find_chat_skill(
    name: str, db_session: Session, user: User, *, with_sandbox: bool
) -> ChatSkill | None:
    """The user's chat skill with this name (``onyx.skills.naming``), as
    ``list_chat_skills`` lists it."""
    return next(
        (
            skill
            for skill in list_chat_skills(db_session, user, with_sandbox=with_sandbox)
            if skill.name == name
        ),
        None,
    )


def fetch_skill(
    skill_id: UUID, *, db_session: Session, user: User
) -> StoredSkill | None:
    """The skill when the user can view it. An app built-in shows only to a
    user who gets it."""
    plugin = db_session.scalars(
        _visible_custom_skill_select(user).where(Plugin.id == skill_id)
    ).one_or_none()
    if plugin is not None:
        return plugin
    skill = db_session.scalars(
        _built_in_skill_select(
            db_session,
            include_unavailable=has_global_permission(user, Permission.MANAGE_PLUGINS),
        ).where(Skill.id == skill_id)
    ).one_or_none()
    if (
        skill is not None
        and skill.built_in_skill_id in EXTERNAL_APP_SKILL_ID_TO_APP_TYPE
        and skill.built_in_skill_id not in built_in_app_skills(user.id, db_session)
    ):
        return None
    return skill


def fetch_editable_skill(
    skill_id: UUID,
    *,
    db_session: Session,
    user: User,
    lock_for_update: bool = False,
    any_plugin: bool = False,
) -> Plugin | None:
    """The plugin of a custom skill the user may edit. Built-in skills are
    never editable. ``any_plugin`` also returns a plugin whose current
    version is not a skill, for a change that does not edit the files:
    sharing, publishing, versions and delete."""
    stmt = select(Plugin).where(Plugin.id == skill_id)
    if not any_plugin:
        stmt = stmt.where(holds_one_root_skill(Plugin.current_version_id.expression))
    stmt = stmt.where(plugin_editable_by_user(user))
    if lock_for_update:
        stmt = stmt.with_for_update(of=Plugin).execution_options(populate_existing=True)
    return db_session.scalars(stmt).one_or_none()


class ChatEditableSkill(BaseModel):
    """A skill that chat authoring may change (`skills/authoring.py`)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    version_id: UUID
    author_user_id: UUID | None
    author_email: str | None
    description: str
    # How many skills that the user may edit have this name.
    same_name_count: int


def _chat_editable_skill_filter(user: User) -> list[ColumnElement[bool]]:
    """The plugins that chat authoring changes: standalone custom skills that
    the user may edit and that no GitHub marketplace syncs."""
    return [
        holds_one_root_skill(Plugin.current_version_id.expression),
        plugin_editable_by_user(user),
        Plugin.marketplace_id.in_(
            select(Marketplace.id).where(Marketplace.kind != MarketplaceKind.GITHUB)
        ),
    ]


def list_chat_editable_skills(
    user: User, db_session: Session, *, offset: int, limit: int
) -> tuple[list[ChatEditableSkill], int]:
    """One page of the skills that chat authoring may change, the user's own
    first, then by name; and how many there are."""
    editable = _chat_editable_skill_filter(user)
    rows = db_session.execute(
        # User.email is mistyped by ty, breaking the select() overload match.
        select(  # ty: ignore[no-matching-overload]
            Plugin.id,
            Plugin.name,
            Plugin.current_version_id,
            Plugin.author_user_id,
            User.email,
            PluginSkill.frontmatter["description"].astext,
        )
        .outerjoin(User, User.id == Plugin.author_user_id)
        .outerjoin(
            PluginSkill,
            and_(
                PluginSkill.plugin_version_id == Plugin.current_version_id,
                PluginSkill.path == "",
            ),
        )
        .where(*editable)
        .order_by(
            (Plugin.author_user_id == user.id).is_not(True), Plugin.name, Plugin.id
        )
        .offset(offset)
        .limit(limit)
    ).all()
    same_name: dict[str, int] = dict(
        db_session.execute(
            select(Plugin.name, func.count())
            .where(Plugin.name.in_({row[1] for row in rows}), *editable)
            .group_by(Plugin.name)
        )
        .tuples()
        .all()
    )
    total = db_session.scalar(select(func.count()).select_from(Plugin).where(*editable))
    return [
        ChatEditableSkill(
            id=plugin_id,
            name=name,
            version_id=version_id,
            author_user_id=author_user_id,
            author_email=author_email,
            description=description or "",
            same_name_count=same_name.get(name, 1),
        )
        for plugin_id, name, version_id, author_user_id, author_email, description in rows
    ], total or 0


def fetch_chat_editable_skills_named(
    name: str, user: User, db_session: Session
) -> list[Plugin]:
    """The skills named `name` that chat authoring may change."""
    return list(
        db_session.scalars(
            select(Plugin)
            .where(Plugin.name == name, *_chat_editable_skill_filter(user))
            .order_by(Plugin.id)
        )
    )


def fetch_chat_editable_skill(
    skill_id: UUID, user: User, db_session: Session
) -> Plugin | None:
    """The skill with id `skill_id`, if chat authoring may change it."""
    return db_session.scalars(
        select(Plugin).where(Plugin.id == skill_id, *_chat_editable_skill_filter(user))
    ).one_or_none()


def add_new_skill__no_commit(
    skill: Skill,
    db_session: Session,
) -> Skill:
    db_session.add(skill)
    db_session.flush()
    return skill


def enable_new_skill__no_commit(
    plugin_id: UUID, user_id: UUID, db_session: Session
) -> None:
    """Turn a new skill on for its author, under the same user lock as
    toggles. Refused with 413 when it puts the user past the skill limit."""
    with check_skill_limit(db_session, user_id):
        set_plugin_preferences__no_commit(user_id, [plugin_id], True, db_session)


def create_custom_skill__no_commit(
    ingested: IngestedBundle,
    user: User,
    db_session: Session,
    *,
    change: "SkillSharingChange | None" = None,
) -> Plugin:
    """Create a custom skill: its plugin, version 1 and plugin_skill row, in
    the caller's transaction. The skill starts in the author's "My uploads"."""
    plugin_id = uuid4()
    with check_skill_limit(db_session, user.id):
        plugin = create_plugin__no_commit(
            plugin_id, ingested.canonical_name, ingested.content, user, db_session
        )
        if change is not None:
            share_skill__no_commit(plugin, change, user, db_session)
    return plugin


def create_uploaded_plugin__no_commit(
    content: PluginVersionContent,
    auto_enable: bool,
    user: User,
    db_session: Session,
    name: str | None = None,
) -> Plugin:
    """``name`` is the plugin name. The manifest name is the default."""
    if content.manifest is None:
        raise RuntimeError("Bug: an uploaded plugin has a manifest.")
    plugin_id = uuid4()
    with check_skill_limit(db_session, user.id):
        plugin = create_plugin__no_commit(
            plugin_id, name or content.manifest.name, content, user, db_session
        )
    if auto_enable:
        enable_new_skill__no_commit(plugin.id, user.id, db_session)
    return plugin


def _add_plugin_version_for_user__no_commit(
    plugin_id: UUID,
    content: PluginVersionContent,
    base_version_id: UUID | None,
    skip_if_unchanged: bool,
    user: User,
    db_session: Session,
) -> tuple[Plugin, PluginVersion | None]:
    lock_user_skill_preferences(user.id, db_session)
    plugin = fetch_editable_skill(
        plugin_id,
        user=user,
        db_session=db_session,
        lock_for_update=True,
        any_plugin=True,
    )
    if plugin is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Plugin not found.")
    refuse_if_synced(plugin)
    with check_skill_limit(db_session, user.id):
        version = add_plugin_version__no_commit(
            plugin=plugin,
            content=content,
            base_version_id=base_version_id,
            created_by=user,
            skip_if_unchanged=skip_if_unchanged,
            db_session=db_session,
        )
    return plugin, version


def add_uploaded_plugin_version__no_commit(
    plugin_id: UUID,
    content: PluginVersionContent,
    user: User,
    db_session: Session,
) -> tuple[Plugin, PluginVersion, bool]:
    """The plugin, its current version, and False when the files equal the
    current version's files and no version was added."""
    plugin, version = _add_plugin_version_for_user__no_commit(
        plugin_id, content, None, True, user, db_session
    )
    if version is not None:
        return plugin, version, True
    if plugin.current_version_id is None:
        raise RuntimeError("Bug: a plugin with a version has a current version.")
    return (
        plugin,
        get_plugin_version(plugin.id, plugin.current_version_id, db_session),
        False,
    )


def skill_enabled_for_user(plugin_id: UUID, user: User, db_session: Session) -> bool:
    """The skill is on for the user."""
    return _user_skill_selection(user, db_session).enabled(plugin_id)


def restore_plugin_version__no_commit(
    plugin_id: UUID,
    content: PluginVersionContent,
    base_version_id: UUID,
    user: User,
    db_session: Session,
) -> PluginVersion | None:
    """None, and no write, when the content equals the current version."""
    return _add_plugin_version_for_user__no_commit(
        plugin_id, content, base_version_id, True, user, db_session
    )[1]


def lock_skill_for_save(plugin: Plugin, user: User, db_session: Session) -> None:
    """Take the save locks in the toggle's order, the user's lock and then the
    plugin row, and check that the user may still edit the skill: the edit
    check before the locks can be stale by now. 404 otherwise."""
    refuse_if_synced(plugin)
    lock_user_skill_preferences(user.id, db_session)
    if (
        fetch_editable_skill(
            plugin.id, user=user, db_session=db_session, lock_for_update=True
        )
        is None
    ):
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")


def lock_skills_for_save(
    skill_ids: list[UUID], user: User, db_session: Session
) -> None:
    """Take the save locks of several skills at once: the user's lock, then
    the plugin rows in id order. Two editors who change the same skills then
    lock them in the same order and cannot deadlock. The later
    `lock_skill_for_save` of each skill finds its locks held."""
    lock_user_skill_preferences(user.id, db_session)
    db_session.execute(
        select(Plugin.id)
        .where(Plugin.id.in_(skill_ids))
        .order_by(Plugin.id)
        .with_for_update(of=Plugin)
    ).all()


def replace_skill_bundle(
    *,
    skill: Plugin,
    ingested: IngestedBundle,
    base_version_id: UUID | None,
    user: User,
    skip_if_unchanged: bool,
    db_session: Session,
    previous_manifest: Callable[[], list[PluginFileEntry]] | None = None,
) -> PluginVersion | None:
    """Add a plugin version with the new bundle. Takes the save locks
    (``lock_skill_for_save``) itself, so the caller can ingest the bundle
    without holding them.

    Returns None, and changes nothing, when ``skip_if_unchanged`` is set and
    the files did not change; the caller then deletes the new blob. The
    previous bundle stays: older versions still point at it. A version that
    puts the acting user past the skill limit is refused with 413.
    """
    lock_skill_for_save(skill, user, db_session)
    with check_skill_limit(db_session, user.id):
        return add_plugin_version__no_commit(
            plugin=skill,
            content=ingested.content,
            base_version_id=base_version_id,
            created_by=user,
            skip_if_unchanged=skip_if_unchanged,
            previous_manifest=previous_manifest,
            db_session=db_session,
        )


def _publish_requested(
    plugin: Plugin,
    public_permission: SkillSharePermission | None,
    db_session: Session,
) -> bool:
    """Check a request for organization access to a custom skill, and return
    whether it publishes. VIEWER publishes. None keeps the skill private and is
    refused for a published skill, because publishing is one-way.
    Organization-wide EDITOR is refused; editors are named users and groups."""
    if public_permission == SkillSharePermission.EDITOR:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The organization cannot get edit access to a skill. Share it with "
            "users or groups as editors instead.",
        )
    if public_permission is None:
        if is_published(plugin, db_session):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "This skill is published to the organization. Publishing cannot "
                "be undone, so the skill cannot be made private.",
            )
        return False
    return True


def set_skill_public_permission(
    *,
    skill: Plugin,
    public_permission: SkillSharePermission | None,
    db_session: Session,
) -> None:
    """Publish a custom skill (VIEWER) or keep it private (None), with no
    permission check. Routes use ``share_skill__no_commit``."""
    if _publish_requested(skill, public_permission, db_session):
        apply_plugin_access_change__no_commit(
            [skill.id], PluginAccessChange(publish=True), None, db_session
        ).raise_first_failure()


def skill_user_states(
    user: User,
    skill_ids: Iterable[UUID],
    db_session: Session,
    selection: _UserSkillSelection | None = None,
) -> dict[UUID, SkillUserState]:
    requested_ids = set(skill_ids)
    if not requested_ids:
        return {}

    if selection is None:
        selection = _user_skill_selection(user, db_session)
    states: dict[UUID, SkillUserState] = {}
    for skill_id, built_in_skill_id in db_session.execute(
        select(Skill.id, Skill.built_in_skill_id).where(
            Skill.id.in_(requested_ids), Skill.built_in_skill_id.is_not(None)
        )
    ):
        states[skill_id] = SkillUserState(
            enabled=built_in_skill_id not in EXTERNAL_APP_SKILL_ID_TO_APP_TYPE
            or built_in_skill_id in selection.built_in_app_skills,
            can_toggle=False,
        )
    hooks_run = load_settings().plugin_hooks == PluginHooksPolicy.ALL
    for skill_id in requested_ids - states.keys():
        state = selection.states.get(skill_id)
        enabled = selection.enabled(skill_id)
        states[skill_id] = SkillUserState(
            enabled=enabled,
            can_toggle=state is not None
            and state.version_is_valid is not False
            and state.installation_policy != PluginInstallationPolicy.REQUIRED,
            required=state is not None
            and state.installation_policy == PluginInstallationPolicy.REQUIRED,
            hooks_paused=hooks_run
            and enabled
            and state is not None
            and not state.runs_current_hooks,
        )
    return states


def set_skill_enabled_for_user(
    *,
    skill_id: UUID,
    enabled: bool,
    user: User,
    db_session: Session,
) -> StoredSkill:
    lock_user_skill_preferences(user.id, db_session)
    skill = fetch_skill(skill_id, user=user, db_session=db_session)
    if skill is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
    # Wait for a change to the plugin that is not committed yet, such as a new
    # REQUIRED setting, so the check below reads it.
    db_session.execute(
        select(Plugin.id).where(Plugin.id == skill.id).with_for_update(of=Plugin)
    )
    if not skill_user_states(user, [skill.id], db_session)[skill.id].can_toggle:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "This skill cannot be enabled or disabled.",
        )
    # A turn-off is never refused.
    limit: AbstractContextManager[None] = (
        check_skill_limit(db_session, user.id) if enabled else nullcontext()
    )
    with limit:
        set_plugin_preferences__no_commit(user.id, [skill.id], enabled, db_session)
    return skill


def set_skill_installation_policy(
    skill: Plugin,
    policy: PluginInstallationPolicy | None,
    db_session: Session,
) -> None:
    """Set the company install setting of a custom skill, with no permission
    check. None follows the marketplace default. Routes use
    ``share_skill__no_commit``."""
    apply_plugin_access_change__no_commit(
        [skill.id],
        PluginAccessChange(company_installation_policy=policy),
        None,
        db_session,
    ).raise_first_failure()


def replace_skill_shares(
    *,
    skill: Plugin,
    db_session: Session,
    user_shares: Mapping[UUID, SkillSharePermission] | None = None,
    group_shares: Mapping[int, SkillSharePermission] | None = None,
) -> None:
    """Replace the user or group shares of a custom skill, with no permission
    check. None leaves that kind unchanged. Routes use
    ``share_skill__no_commit``."""
    apply_plugin_access_change__no_commit(
        [skill.id],
        PluginAccessChange(
            user_grants=_user_grants(user_shares),
            group_grants=_group_grants(group_shares),
        ),
        None,
        db_session,
    ).raise_first_failure()


def fetch_new_skill_owner(new_owner_user_id: UUID, db_session: Session) -> User:
    """The user that can receive skill ownership, or an OnyxError."""
    target = fetch_user_by_id(db_session, new_owner_user_id)
    if target is None:
        raise OnyxError(OnyxErrorCode.NOT_FOUND, "New owner not found.")
    if not target.is_active:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Ownership can only be transferred to an active user.",
        )
    if target.account_type is not None and target.account_type != AccountType.STANDARD:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Ownership cannot be transferred to bots or service accounts.",
        )
    return target


def transfer_skill_ownership(
    *,
    skill: Plugin,
    new_owner_user_id: UUID,
    db_session: Session,
    on_name_clash: NameClashAction = "raise",
    name: str | None = None,
) -> None:
    """Make another user the owner. The previous owner keeps EDITOR. A private
    skill moves to the new owner's "My uploads", under ``name`` when given.
    On a name clash there,
    "raise" refuses with CONFLICT and "rename" takes the next free name. A
    published skill stays published."""
    refuse_if_synced(skill)
    previous_owner_user_id = skill.author_user_id
    if new_owner_user_id == previous_owner_user_id:
        return

    try:
        transfer_plugin__no_commit(
            skill.id, new_owner_user_id, db_session, on_name_clash, name
        )
    except IntegrityError as e:
        if is_fk_violation(e):
            raise OnyxError(
                OnyxErrorCode.INVALID_INPUT,
                "New owner user does not exist.",
            ) from e
        raise
    # The author has no share, so the new owner's share goes.
    apply_plugin_access_change__no_commit(
        [skill.id],
        PluginAccessChange(
            user_grants=(
                (
                    PluginUserGrant(
                        user_id=previous_owner_user_id,
                        permission=SkillSharePermission.EDITOR,
                    ),
                )
                if previous_owner_user_id is not None
                else ()
            ),
            mode=PluginAccessMode.ADD_ONLY,
        ),
        None,
        db_session,
    ).raise_first_failure()


def transfer_private_plugins__no_commit(
    *,
    user_id: UUID,
    new_owner_user_id: UUID,
    db_session: Session,
) -> PrivatePluginsTransfer:
    """Transfer each private plugin that blocks the user's delete to the new
    owner. A name clash takes the next free name."""
    if new_owner_user_id == user_id:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "The new owner must be a different user.",
        )
    fetch_new_skill_owner(new_owner_user_id, db_session)
    # Lock in id order, as the other plugin writers do, then rename in name
    # order.
    locked = db_session.scalars(
        private_plugins_blocking_user_delete(user_id)
        .order_by(None)
        .order_by(Plugin.id)
        .with_for_update(of=Plugin)
    ).all()
    plugins = sorted(locked, key=lambda plugin: (plugin.name, plugin.id))
    plugin_ids = [plugin.id for plugin in plugins]
    renames: list[PluginRename] = []
    for plugin in plugins:
        old_name = plugin.name
        transfer_skill_ownership(
            skill=plugin,
            new_owner_user_id=new_owner_user_id,
            db_session=db_session,
            on_name_clash="rename",
        )
        if plugin.name != old_name:
            renames.append(
                PluginRename(
                    plugin_id=plugin.id, old_name=old_name, new_name=plugin.name
                )
            )
    return PrivatePluginsTransfer(plugin_ids=plugin_ids, renames=renames)


def delete_skill(skill: Plugin, db_session: Session) -> list[str]:
    """Hard-delete a custom skill's plugin, and return every bundle file of
    its versions for caller cleanup. The caller holds the plugin row lock.

    Also deletes the old skill row with the same id, so a rollback does not
    show the skill again."""
    bundle_file_ids = {
        file_id
        for file_id in db_session.scalars(
            select(PluginVersion.bundle_file_id).where(
                PluginVersion.plugin_id == skill.id
            )
        )
        if file_id is not None
    }
    db_session.execute(delete(Plugin).where(Plugin.id == skill.id))
    db_session.execute(
        delete(Skill).where(Skill.id == skill.id, Skill.built_in_skill_id.is_(None))
    )
    db_session.flush()
    return sorted(bundle_file_ids)


def persist_skill_validity(
    updates: Iterable[SkillValidityUpdate],
) -> None:
    """Classify the plugin's unclassified versions that hold the observed
    bundle."""
    classified = [item for item in updates if item.bundle_file_id is not None]
    if not classified:
        return

    with get_session_with_current_tenant() as db_session:
        for validity_update in classified:
            db_session.execute(
                update(PluginVersion)
                .where(
                    PluginVersion.plugin_id == validity_update.skill_id,
                    PluginVersion.bundle_file_id == validity_update.bundle_file_id,
                    PluginVersion.is_valid.is_(None),
                )
                .values(is_valid=validity_update.is_valid)
            )
        db_session.commit()


class SkillSharingChange(BaseModel):
    """A partial update to a skill's access, as the skills API sends it. None
    shares leave that kind unchanged; set_public_permission marks
    public_permission as supplied. ``installation_policy``: UNSET keeps it,
    None means "use the marketplace default", and a value sets that value."""

    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    public_permission: SkillSharePermission | None = None
    set_public_permission: bool = False
    installation_policy: PluginInstallationPolicy | None | UnsetType = UNSET
    user_shares: Mapping[UUID, SkillSharePermission] | None = None
    group_shares: Mapping[int, SkillSharePermission] | None = None
    group_settings: Mapping[int, PluginInstallationPolicy | None] | None = None


SkillBulkAction = Literal["enable", "disable", "delete"]


def ensure_can_edit_org_visibility(plugin: Plugin, user: User) -> None:
    refuse_if_synced(plugin)
    if plugin.author_user_id == user.id:
        return
    if has_global_permission(user, Permission.MANAGE_PLUGINS):
        return
    raise OnyxError(
        OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
        "You do not have permission to change organization-wide skill access.",
    )


def _user_grants(
    shares: Mapping[UUID, SkillSharePermission] | None,
) -> tuple[PluginUserGrant, ...] | None:
    if shares is None:
        return None
    return tuple(
        PluginUserGrant(user_id=user_id, permission=permission)
        for user_id, permission in shares.items()
    )


def _group_grants(
    shares: Mapping[int, SkillSharePermission] | None,
) -> tuple[PluginGroupGrant, ...] | None:
    if shares is None:
        return None
    return tuple(
        PluginGroupGrant(group_id=group_id, permission=permission)
        for group_id, permission in shares.items()
    )


def _plugin_access_change(
    change: SkillSharingChange,
    mode: PluginAccessMode,
) -> PluginAccessChange:
    """The plugin change for a skills API change. Organization access is
    checked per skill (``_publish_requested``); VIEWER publishes."""
    return PluginAccessChange(
        user_grants=_user_grants(change.user_shares),
        group_grants=_group_grants(change.group_shares),
        group_settings=(
            tuple(
                PluginGroupSetting(group_id=group_id, installation_policy=policy)
                for group_id, policy in change.group_settings.items()
            )
            if change.group_settings is not None
            else None
        ),
        publish=change.set_public_permission
        and change.public_permission == SkillSharePermission.VIEWER,
        company_installation_policy=change.installation_policy,
        mode=mode,
    )


PERSONAL_SYNCED_PLUGIN_UNSHARED = (
    "Only the owner of a personal marketplace gets its plugins. "
    "Add the marketplace for the company to share them."
)


def _check_skill_access_change(
    plugin: Plugin, change: SkillSharingChange, user: User, db_session: Session
) -> None:
    if is_personal_synced(plugin) and (
        change.user_shares
        or change.group_shares
        or change.group_settings
        or not isinstance(change.installation_policy, UnsetType)
    ):
        raise OnyxError(OnyxErrorCode.INVALID_INPUT, PERSONAL_SYNCED_PLUGIN_UNSHARED)
    if change.set_public_permission:
        ensure_can_edit_org_visibility(plugin, user)
        _publish_requested(plugin, change.public_permission, db_session)


def publish_skill__no_commit(
    plugin: Plugin,
    base_version_id: UUID | None,
    user: User,
    db_session: Session,
) -> None:
    """Publish the current version of a skill: a first publish for a private
    skill, a publish update for a published one. Only the author or an
    organization-wide manager publishes. Under the Publishing setting this can
    make a review request instead, or be refused. The caller holds the plugin
    row lock."""
    ensure_can_edit_org_visibility(plugin, user)
    check_base_version(plugin, base_version_id)
    if plugin.published_version_id == plugin.current_version_id:
        return
    hooks = get_versions_hooks(
        (
            version_id
            for version_id in (plugin.current_version_id, plugin.published_version_id)
            if version_id is not None
        ),
        db_session,
    )
    publish_or_request_review__no_commit(
        plugin,
        plugin.current_version_id,
        user,
        # A setting that cannot be read stops the publish.
        load_settings(raise_on_error=True).plugin_publishing,
        (hook for version_hooks in hooks.values() for hook in version_hooks),
        db_session,
    )


_NO_PENDING_REQUEST = "This version has no pending publish request."


def approve_skill_review__no_commit(
    plugin: Plugin, version_id: UUID, admin: User, db_session: Session
) -> None:
    """Publish the version of the pending request. A first publish moves the
    skill to the Organization library, and a name clash there is refused with
    CONFLICT. The caller holds the plugin row lock."""
    if (
        end_pending_review__no_commit(
            plugin.id, PluginReviewStatus.APPROVED, admin.id, db_session, version_id
        )
        is None
    ):
        raise OnyxError(OnyxErrorCode.CONFLICT, _NO_PENDING_REQUEST)
    publish_version__no_commit(plugin, version_id, db_session)


def deny_skill_review__no_commit(
    plugin: Plugin,
    version_id: UUID,
    admin: User,
    reason: str | None,
    db_session: Session,
) -> None:
    """Deny the pending request, and notify the user who made it. The caller
    holds the plugin row lock."""
    denied = end_pending_review__no_commit(
        plugin.id, PluginReviewStatus.DENIED, admin.id, db_session, version_id, reason
    )
    if denied is None:
        raise OnyxError(OnyxErrorCode.CONFLICT, _NO_PENDING_REQUEST)
    if denied.requested_by_user_id is None:
        return
    version_number = get_plugin_version(
        plugin.id, version_id, db_session
    ).version_number
    create_notification(
        user_id=denied.requested_by_user_id,
        notif_type=NotificationType.SKILL_REVIEW_DENIED,
        db_session=db_session,
        title=f'Version {version_number} of "{plugin.name}" was not approved',
        description=reason,
        additional_data=SkillReviewDeniedNotificationData(
            review_request_id=denied.id,
            # The page tab that holds the version picker.
            link=(
                f"/app/customize/skills/{plugin.id}?tab=versions"
                if version_is_skill(version_id, db_session)
                else f"/app/customize/plugins/{plugin.id}?tab=versions"
            ),
        ).model_dump(mode="json"),
        autocommit=False,
    )


def list_review_requests(db_session: Session) -> Sequence[Row[Any]]:
    """Every pending request, oldest version first. Labels match the fields of
    ``SkillReviewRequestResponse``."""
    pending: type[PluginVersion] = aliased(PluginVersion)
    published: type[PluginVersion] = aliased(PluginVersion)
    author_email: KeyedColumnElement[str] = User.__table__.c.email
    return db_session.execute(
        select(
            Plugin.id.label("skill_id"),
            Plugin.name.label("name"),
            pending.id.label("version_id"),
            pending.version_number.label("version_number"),
            published.version_number.label("published_version_number"),
            author_email.label("author_email"),
            pending.created_at.label("version_created_at"),
        )
        .join(
            PluginReviewRequest,
            and_(
                PluginReviewRequest.plugin_id == Plugin.id,
                PluginReviewRequest.status == PluginReviewStatus.PENDING,
            ),
        )
        .join(pending, pending.id == PluginReviewRequest.version_id)
        .outerjoin(published, published.id == Plugin.published_version_id)
        .outerjoin(User.__table__, User.__table__.c.id == Plugin.author_user_id)
        .order_by(pending.created_at, pending.id)
    ).all()


def share_skill__no_commit(
    plugin: Plugin,
    change: SkillSharingChange,
    user: User,
    db_session: Session,
) -> None:
    """Apply an access change to one skill through its plugin. Supplied user
    and group shares replace the current ones."""
    _check_skill_access_change(plugin, change, user, db_session)
    result = apply_plugin_access_change__no_commit(
        [plugin.id],
        _plugin_access_change(change, PluginAccessMode.REPLACE),
        user,
        db_session,
    )
    result.raise_first_failure()


class SkillBulkShareResult(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, arbitrary_types_allowed=True)

    succeeded: list[UUID]
    # Skill id and the reason, in skill id order.
    failed: list[tuple[UUID, str]]


def bulk_share_skills__no_commit(
    skill_ids: Iterable[UUID],
    change: SkillSharingChange,
    user: User,
    db_session: Session,
) -> SkillBulkShareResult:
    """Apply one access change to many skills through their plugins. Shares
    are add-only. A skill the user cannot edit, or whose change is refused or
    fails, is reported and changes nothing; the other skills still change. A
    refusal for the whole set fails every skill."""
    failed: dict[UUID, str] = {}
    candidates: list[UUID] = []
    for skill_id in sorted(set(skill_ids)):
        plugin = fetch_editable_skill(
            skill_id,
            user=user,
            db_session=db_session,
            lock_for_update=True,
            any_plugin=True,
        )
        if plugin is None:
            failed[skill_id] = "Skill not found"
            continue
        try:
            _check_skill_access_change(plugin, change, user, db_session)
        except OnyxError as exc:
            failed[skill_id] = exc.detail
            continue
        candidates.append(skill_id)

    if candidates:
        try:
            with db_session.begin_nested():
                result = apply_plugin_access_change__no_commit(
                    candidates,
                    _plugin_access_change(change, PluginAccessMode.ADD_ONLY),
                    user,
                    db_session,
                )
        except OnyxError as exc:
            failed |= dict.fromkeys(candidates, exc.detail)
        else:
            failed |= {
                skill_id: exc.detail for skill_id, exc in result.failures.items()
            }
    return SkillBulkShareResult(
        succeeded=[skill_id for skill_id in candidates if skill_id not in failed],
        failed=sorted(failed.items()),
    )


def may_delete_skill(
    *, synced: bool, published: bool, required_for_anyone: bool, user: User
) -> bool:
    """A user who can edit a skill deletes it, except a published skill or one
    REQUIRED for anyone, which needs organization-wide MANAGE_PLUGINS. A
    plugin synced from GitHub is not deleted here; removing its marketplace
    deletes it. The delete route and ``SkillResponse.can_delete`` use this one
    rule."""
    if synced:
        return False
    return not (published or required_for_anyone) or has_global_permission(
        user, Permission.MANAGE_PLUGINS
    )


def delete_skill_for_user__no_commit(
    plugin: Plugin, user: User, db_session: Session
) -> list[str]:
    """Delete a skill the user may edit. Only a user with organization-wide
    MANAGE_PLUGINS can delete a published skill. Returns the bundle file ids
    for caller cleanup."""
    refuse_if_synced(plugin)
    published = is_published(plugin, db_session)
    required_for_anyone = bool(
        db_session.scalar(
            select(
                exists().where(
                    Plugin.id == plugin.id,
                    Marketplace.id == Plugin.marketplace_id,
                    plugin_required_for_anyone(Plugin, Marketplace),
                )
            )
        )
    )
    if not may_delete_skill(
        synced=is_synced(plugin),
        published=published,
        required_for_anyone=required_for_anyone,
        user=user,
    ):
        raise OnyxError(
            OnyxErrorCode.INSUFFICIENT_PERMISSIONS,
            "This skill is published to the organization. Only an "
            "organization-wide skill manager can delete it."
            if published
            else "Only an organization-wide skill manager can delete a required skill.",
        )
    return delete_skill(plugin, db_session)


def create_skill_from_bundle__no_commit(
    ingested: IngestedBundle,
    change: SkillSharingChange | None,
    auto_enable: bool,
    user: User,
    db_session: Session,
) -> Plugin:
    """Create a skill from a stored bundle inside a savepoint, so a rejected
    access change rolls back this skill only."""
    with db_session.begin_nested():
        plugin = create_custom_skill__no_commit(
            ingested, user, db_session, change=change
        )
        if auto_enable:
            enable_new_skill__no_commit(plugin.id, user.id, db_session)
    return plugin


def bulk_update_skill__no_commit(
    skill_id: UUID,
    action: SkillBulkAction,
    user: User,
    db_session: Session,
) -> list[str]:
    """Apply one bulk enable, disable or delete to one skill inside a
    savepoint, so a failure rolls back this skill only. Returns, for a
    delete, the bundle file ids for caller cleanup. Bulk sharing uses
    ``bulk_share_skills__no_commit``."""
    with db_session.begin_nested():
        if action in ("enable", "disable"):
            set_skill_enabled_for_user(
                skill_id=skill_id,
                enabled=action == "enable",
                user=user,
                db_session=db_session,
            )
            return []
        plugin = fetch_editable_skill(
            skill_id,
            user=user,
            db_session=db_session,
            lock_for_update=True,
            any_plugin=True,
        )
        if plugin is None:
            raise OnyxError(OnyxErrorCode.NOT_FOUND, "Skill not found")
        return delete_skill_for_user__no_commit(plugin, user, db_session)
