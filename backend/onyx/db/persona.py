from collections.abc import Collection, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, delete, func, not_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased, load_only, selectinload

from onyx.access.hierarchy_access import get_user_external_group_ids
from onyx.auth.permission_projection import persona_permissions
from onyx.auth.permissions import has_global_permission, has_permission
from onyx.auth.scoped_permissions import assert_within_scope, within_scope
from onyx.configs.constants import DEFAULT_PERSONA_ID, NotificationType
from onyx.db.constants import SLACK_BOT_PERSONA_PREFIX
from onyx.db.document_access import get_accessible_documents_by_ids
from onyx.db.document_set import (
    DOCUMENT_SET_SUMMARY_LOADS,
    filter_document_set_ids_by_user_access,
)
from onyx.db.enums import (
    AccountType,
    LinkValue,
    Permission,
    PermissionAuthority,
    PersonaSharePermission,
    PersonaSharingStatus,
    PluginInstallationPolicy,
    UserFileStatus,
)
from onyx.db.hierarchy import filter_accessible_hierarchy_node_ids
from onyx.db.integration_access import load_user_integration_states
from onyx.db.integration_policy import (
    legacy_tool_integration_links,
    list_persona_integration_snapshots,
    list_persona_link_settings,
    list_persona_mcp_tools,
    list_persona_openapi_tools,
    write_persona_integration_links__no_commit,
)
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    Document,
    DocumentSet,
    HierarchyNode,
    Integration,
    Persona,
    Persona__Tool,
    Persona__User,
    Persona__UserGroup,
    PersonaLabel,
    StarterMessage,
    Tool,
    User,
    User__UserGroup,
    UserFile,
    UserGroup,
)
from onyx.db.notification import create_notification
from onyx.db.permissions import SKIP_USER_PERMISSIONS
from onyx.db.persona_access import (
    get_active_persona_ids_for_user,
    write_persona_preferences__no_commit,
)
from onyx.db.persona_sharing import (
    get_persona_access_level,
    get_user_group_ids_for_user,
    persona_ownership_is_vacant,
)
from onyx.db.scoped_permissions import (
    fetch_managed_group_ids,
    scoped_group_ids_subquery,
    within_managed_scope_clause,
)
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.integrations.models import PersonaIntegrationLink
from onyx.prompts.chat_prompts import DEFAULT_SYSTEM_PROMPT
from onyx.server.features.persona.models import (
    AdminAgentListItem,
    FullPersonaSnapshot,
    MinimalPersonaSnapshot,
    PersonaSharedNotificationData,
    PersonaSnapshot,
    PersonaUpsertRequest,
)
from onyx.server.features.tool.tool_visibility import (
    should_expose_tool_to_fe,
)
from onyx.skills.naming import DELEGATED_AGENT_PREFIX
from onyx.utils.logger import setup_logger
from onyx.utils.variable_functionality import fetch_versioned_implementation

logger = setup_logger()


def get_default_behavior_persona(
    db_session: Session,
    eager_load_for_tools: bool = False,
) -> Persona | None:
    stmt = select(Persona).where(Persona.id == DEFAULT_PERSONA_ID)
    if eager_load_for_tools:
        stmt = stmt.options(
            selectinload(Persona.tools),
            selectinload(Persona.document_sets),
            selectinload(Persona.attached_documents),
            selectinload(Persona.hierarchy_nodes),
        )
    return db_session.scalars(stmt).first()


def _add_user_filters(
    stmt: Select[tuple[Persona]], user: User, get_editable: bool = True
) -> Select[tuple[Persona]]:
    if has_global_permission(user, Permission.MANAGE_AGENTS):
        return stmt
    if not get_editable and has_global_permission(user, Permission.READ_AGENTS):
        return stmt

    stmt = stmt.distinct()
    Persona__UG = aliased(Persona__UserGroup)
    User__UG = aliased(User__UserGroup)
    """
    Join chain: Persona -> Persona__UserGroup (group share rows) ->
    User__UserGroup (membership in the share group), plus direct
    Persona__User share rows.
    """
    stmt = (
        stmt.outerjoin(Persona__UG)
        .outerjoin(
            User__UserGroup,
            User__UserGroup.user_group_id == Persona__UG.user_group_id,
        )
        .outerjoin(
            Persona__User,
            Persona__User.persona_id == Persona.id,
        )
    )

    # Anonymous users only see public Personas
    if user.is_anonymous:
        return stmt.where(Persona.is_public == True)  # noqa: E712

    user_group_ids = select(User__UG.user_group_id).where(User__UG.user_id == user.id)

    # Owner: the owning user, or any member of the owning group
    owner_clause = (Persona.user_id == user.id) | (
        Persona.owner_group_id.in_(user_group_ids)
    )

    if get_editable:
        where_clause = owner_clause
        # EDITOR-level direct share
        where_clause |= (Persona__User.user_id == user.id) & (
            Persona__User.permission == PersonaSharePermission.EDITOR
        )
        # EDITOR-level group share (any member of the share group)
        where_clause |= (User__UserGroup.user_id == user.id) & (
            Persona__UG.permission == PersonaSharePermission.EDITOR
        )
        # Org-wide edit
        where_clause |= (Persona.is_public == True) & (  # noqa: E712
            Persona.public_permission == PersonaSharePermission.EDITOR
        )
        # Scoped group manager: PRIVATE agents whose every group they manage
        # (empty managed subquery for a non-manager → contributes no rows).
        where_clause |= within_managed_scope_clause(
            resource_id_col=Persona.id,
            junction_resource_col=Persona__UserGroup.persona_id,
            junction_group_col=Persona__UserGroup.user_group_id,
            non_public_clause=Persona.is_public.is_(False),
            managed_subq=scoped_group_ids_subquery(user),
        )
    else:
        where_clause = User__UserGroup.user_id == user.id
        where_clause |= Persona.is_public == True  # noqa: E712
        where_clause |= Persona__User.user_id == user.id
        where_clause |= owner_clause

    return stmt.where(where_clause)


def fetch_persona_by_id_for_user(
    db_session: Session,
    persona_id: int,
    user: User,
    get_editable: bool = True,
    include_deleted: bool = False,
) -> Persona:
    """Load an agent the user may act on. Soft-deleted rows are excluded by default —
    every caller mutates the agent, and a deleted one shouldn't be reachable. The one
    opt-in is ``upsert_persona`` *creating* over a deleted same-name row, which it
    recycles; editing by id never opts in."""
    stmt = select(Persona).where(Persona.id == persona_id).distinct()
    if not include_deleted:
        stmt = stmt.where(Persona.deleted.is_(False))
    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=get_editable)
    persona = db_session.scalars(stmt).one_or_none()
    if not persona:
        raise OnyxError(
            OnyxErrorCode.UNAUTHORIZED,
            f"Persona with ID {persona_id} does not exist or user is not authorized to access it",
        )
    return persona


def get_best_persona_id_for_user(
    db_session: Session, user: User, persona_id: int | None = None
) -> int | None:
    if persona_id is not None:
        stmt = select(Persona).where(Persona.id == persona_id).distinct()
        stmt = _add_user_filters(
            stmt=stmt,
            user=user,
            # We don't want to filter by editable here, we just want to see if the
            # persona is usable by the user
            get_editable=False,
        )
        persona = db_session.scalars(stmt).one_or_none()
        if persona:
            return persona.id

    # If the persona is not found, or the slack bot is using doc sets instead of personas,
    # we need to find the best persona for the user
    # This is the persona with the highest display priority that the user has access to
    stmt = select(Persona).order_by(Persona.display_priority.desc()).distinct()
    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=True)
    persona = db_session.scalars(stmt).one_or_none()
    return persona.id if persona else None


def _get_persona_by_name(
    persona_name: str, user: User | None, db_session: Session
) -> Persona | None:
    """Fetch a persona by name with access control.

    Access rules:
    - user=None (system operations): can see all personas
    - Admin users: can see all personas
    - Non-admin users: can only see their own personas
    """
    stmt = select(Persona).where(Persona.name == persona_name)
    if user and not has_global_permission(user, Permission.MANAGE_AGENTS):
        stmt = stmt.where(Persona.user_id == user.id)
    result = db_session.execute(stmt).scalar_one_or_none()
    return result


def apply_persona_user_share_diff(
    persona_id: int,
    desired_shares: dict[UUID, PersonaSharePermission],
    creator_user_id: UUID | None,
    db_session: Session,
) -> None:
    """Reconcile persona__user rows to ``desired_shares``: delete missing,
    update changed levels in place, insert + notify genuinely new users.
    Level-only changes never re-notify."""
    existing_rows = (
        db_session.query(Persona__User)
        .filter(Persona__User.persona_id == persona_id)
        .all()
    )
    existing_by_user = {row.user_id: row for row in existing_rows if row.user_id}

    for user_id, row in existing_by_user.items():
        if user_id not in desired_shares:
            db_session.delete(row)
        elif row.permission != desired_shares[user_id]:
            row.permission = desired_shares[user_id]

    for user_id, permission in desired_shares.items():
        if user_id in existing_by_user:
            continue
        db_session.add(
            Persona__User(persona_id=persona_id, user_id=user_id, permission=permission)
        )
        if user_id != creator_user_id:
            create_notification(
                user_id=user_id,
                notif_type=NotificationType.PERSONA_SHARED,
                title="A new agent was shared with you!",
                db_session=db_session,
                additional_data=PersonaSharedNotificationData(
                    persona_id=persona_id,
                ).model_dump(),
            )


def resolve_desired_user_shares(
    persona_id: int,
    user_ids: list[UUID] | None,
    user_shares: dict[UUID, PersonaSharePermission] | None,
    db_session: Session,
) -> dict[UUID, PersonaSharePermission] | None:
    """Merge the legacy id-list and leveled-share inputs into one desired map.
    Legacy ids keep an existing row's level (new rows default to VIEWER) so
    pre-permission callers can't downgrade editors."""
    if user_shares is not None:
        return dict(user_shares)
    if user_ids is None:
        return None
    existing = {
        row.user_id: row.permission
        for row in db_session.query(Persona__User)
        .filter(Persona__User.persona_id == persona_id)
        .all()
        if row.user_id
    }
    return {
        user_id: existing.get(user_id, PersonaSharePermission.VIEWER)
        for user_id in set(user_ids)
    }


def update_persona_access(
    persona_id: int,
    creator_user_id: UUID | None,
    db_session: Session,
    acting_user: User,  # noqa: ARG001  (lockstep with EE; MIT has no group sharing)
    is_public: bool | None = None,
    user_ids: list[UUID] | None = None,
    group_ids: list[int] | None = None,
    user_shares: dict[UUID, PersonaSharePermission] | None = None,
    group_shares: dict[int, PersonaSharePermission] | None = None,
    public_permission: PersonaSharePermission | None = None,
    original_is_public: bool | None = None,  # noqa: ARG001  (lockstep with EE)
) -> None:
    """Updates the access settings for a persona including public status and user shares.

    NOTE: Callers are responsible for committing."""

    needs_sync = False
    if is_public is not None or public_permission is not None:
        needs_sync = True
        persona = db_session.query(Persona).filter(Persona.id == persona_id).first()
        if persona:
            if is_public is not None:
                persona.is_public = is_public
            if public_permission is not None:
                persona.public_permission = public_permission

    # NOTE: For share inputs, `None` means "leave unchanged", empty means
    # "clear all shares", and non-empty means "replace with these shares".
    desired_user_shares = resolve_desired_user_shares(
        persona_id, user_ids, user_shares, db_session
    )
    if desired_user_shares is not None:
        needs_sync = True
        apply_persona_user_share_diff(
            persona_id, desired_user_shares, creator_user_id, db_session
        )

    # MIT doesn't support group-based sharing, so we allow clearing (no-op since
    # there shouldn't be any) but raise an error if trying to add actual groups.
    if group_ids is not None or group_shares is not None:
        needs_sync = True
        db_session.query(Persona__UserGroup).filter(
            Persona__UserGroup.persona_id == persona_id
        ).delete(synchronize_session="fetch")

        if group_ids or group_shares:
            raise NotImplementedError("Onyx MIT does not support group-based sharing")

    # When sharing changes, user file ACLs need to be updated in the vector DB
    if needs_sync:
        mark_persona_user_files_for_sync(persona_id, db_session)


def _assert_persona_update_within_managed_scope(
    persona_id: int | None,
    request: PersonaUpsertRequest,
    user: User,
    db_session: Session,
) -> None:
    _assert_persona_edit_within_managed_scope(
        persona_id, request.groups, user, db_session
    )


def _assert_persona_edit_within_managed_scope(
    persona_id: int | None,
    requested_groups: list[int] | None,
    user: User,
    db_session: Session,
) -> None:
    """GATE 2 for a scoped group manager on the create/update path. Global holders and
    non-managers are untouched. A SCOPED manager may only act on a currently-private agent
    whose groups — current and requested — are ones they manage. Groups and privacy are
    re-read from the DB, not trusted from the request.

    Publishing is NOT gated here: it's owner-or-admin via ``can_delete_persona`` in
    ``upsert_persona``, so an owner who happens to manage a group keeps that right."""
    if has_permission(user, Permission.MANAGE_AGENTS) is not PermissionAuthority.SCOPED:
        return
    # Lock before reading — a content-only edit carries no groups, so update_persona_access
    # skips its own gate and a reassignment could land between this check and the write.
    # populate_existing stops an already-loaded row from serving pre-lock state.
    persona = (
        db_session.query(Persona)
        .populate_existing()
        .filter(Persona.id == persona_id)
        .with_for_update()
        .first()
        if persona_id is not None
        else None
    )
    current_group_ids: list[int] = []
    current_is_public = False
    if persona is not None:
        current_group_ids = [group.id for group in persona.groups]
        current_is_public = persona.is_public
    requested_group_ids = (
        list(requested_groups) if requested_groups is not None else current_group_ids
    )
    # Personal (no-group) agent: not a group-scoped resource, so nothing to authorize.
    if not current_group_ids and not requested_group_ids:
        return
    # Managing a group never subtracts a right the actor holds as owner, so an edit that
    # leaves the groups alone is theirs — the editor round-trips them on every save.
    # Requesting a different set still hits the gate below, and the EE group-share gate
    # re-checks the diff at the per-group levels this request can't carry.
    if (
        persona is not None
        and set(requested_group_ids) == set(current_group_ids)
        and can_delete_persona(user, persona, db_session)
    ):
        return
    assert_within_scope(
        user,
        db_session,
        permission=Permission.MANAGE_AGENTS,
        current_group_ids=current_group_ids,
        requested_group_ids=requested_group_ids,
        # Current state only, matching persona_edit_within_scope: an already-public agent
        # is in nobody's managed scope; publishing a private one is the owner's call.
        is_non_public=not current_is_public,
    )


def persona_edit_within_scope(
    user: User,
    db_session: Session,
    *,
    group_ids: list[int],
    is_public: bool,
    is_owner: bool = False,
    managed_group_ids: set[int] | None = None,
) -> bool:
    """Read-mode of ``_assert_persona_update_within_managed_scope`` (requested := current).
    Non-SCOPED holders, personal (no-group) agents, and the owner pass — read-mode never
    changes the groups, which is the guard's owner exemption. Otherwise a scoped manager
    passes only when within_scope holds. Pinned to that guard by the contract test."""
    if has_permission(user, Permission.MANAGE_AGENTS) is not PermissionAuthority.SCOPED:
        return True
    if not group_ids:
        return True
    if is_owner:
        return True
    return within_scope(
        user,
        db_session,
        permission=Permission.MANAGE_AGENTS,
        current_group_ids=group_ids,
        requested_group_ids=group_ids,
        is_non_public=not is_public,
        managed_group_ids=managed_group_ids,
    )


def can_edit_persona(
    user: User,
    persona: Persona,
    db_session: Session,
    *,
    is_editable: bool,
    managed_group_ids: set[int] | None = None,
    user_group_ids: set[int] | None = None,
) -> bool:
    """The get_editable filter is a superset (owner ∪ EDITOR-share ∪ managed-scope), so a
    scoped manager EDITOR-shared on an out-of-scope grouped agent qualifies there but is
    ANDed out by the managed-scope gate — matching the write path. ``is_editable`` is that
    filter's result; ``user_group_ids`` preloads the owner check's group lookup."""
    if not is_editable:
        return False
    return persona_edit_within_scope(
        user,
        db_session,
        group_ids=[group.id for group in persona.groups],
        is_public=persona.is_public,
        is_owner=can_delete_persona(
            user, persona, db_session, user_group_ids=user_group_ids
        ),
        managed_group_ids=managed_group_ids,
    )


def is_persona_editable_by_user(
    db_session: Session, persona_id: int, user: User
) -> bool:
    """Non-raising editability check via the same get_editable filter the edit affordance
    should reflect (superset: owner ∪ EDITOR-share ∪ managed-scope)."""
    stmt = select(Persona).where(Persona.id == persona_id).distinct()
    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=True)
    return db_session.scalars(stmt).one_or_none() is not None


def can_view_persona_stats(
    user: User,
    persona: Persona,
    db_session: Session,
    *,
    user_group_ids: set[int] | None = None,
) -> bool:
    """READ_AGENT_ANALYTICS plus ownership — a global MANAGE_AGENTS holder implies both,
    so reads any agent. Mirrors ee ``user_can_view_assistant_stats`` (pinned by the
    contract test); EE-only, but the gate is trivially MIT-computable."""
    if not has_global_permission(user, Permission.READ_AGENT_ANALYTICS):
        return False
    return can_delete_persona(user, persona, db_session, user_group_ids=user_group_ids)


def can_delete_persona(
    user: User,
    persona: Persona,
    db_session: Session,
    *,
    user_group_ids: set[int] | None = None,
) -> bool:
    """Owner-or-admin — mirrors the delete/publish handlers' ownership check (via
    ``get_persona_by_id(is_for_edit=True)``): a global MANAGE_AGENTS holder, the owner,
    or an owner-group member. A scoped manager is NOT included: deleting or publishing a
    managed-group agent is owner/admin only, not a manager scope.

    ``user_group_ids`` lets a caller pass a preloaded set so per-row stamping issues no
    DB query; ``None`` re-queries."""
    if has_global_permission(user, Permission.MANAGE_AGENTS):
        return True
    if persona.user_id == user.id:
        return True
    if persona.owner_group_id is not None:
        group_ids = (
            user_group_ids
            if user_group_ids is not None
            else get_user_group_ids_for_user(db_session, user.id)
        )
        return persona.owner_group_id in group_ids
    return False


def _editable_persona_ids_among(
    db_session: Session, user: User, persona_ids: list[int]
) -> set[int]:
    """Subset of ``persona_ids`` the user may edit, via the same get_editable filter the
    write path enforces — one query for the whole page instead of a per-persona check."""
    if not persona_ids:
        return set()
    stmt = select(Persona).where(Persona.id.in_(persona_ids))
    stmt = _add_user_filters(stmt=stmt, user=user, get_editable=True)
    return set(db_session.scalars(stmt.with_only_columns(Persona.id)).all())


def stamp_persona_permissions(
    snapshots: Sequence[MinimalPersonaSnapshot | PersonaSnapshot | AdminAgentListItem],
    personas: Sequence[Persona],
    user: User,
    db_session: Session,
    user_group_ids: set[int],
) -> None:
    """Stamp each list snapshot with the same affordance map the single-agent GET does,
    so cards gate their icons without a per-card refetch. Shared inputs (editable set,
    managed scope, admin flags) are batched so a page costs a fixed number of queries,
    not one per persona. ``snapshots`` and ``personas`` must be in the same order."""
    editable_ids = _editable_persona_ids_among(
        db_session, user, [persona.id for persona in personas]
    )
    # Only scoped managers consult the managed set (GLOBAL/NONE short-circuit earlier);
    # preload it once so per-row can_edit_persona issues no query.
    managed_group_ids = (
        fetch_managed_group_ids(user, db_session)
        if has_permission(user, Permission.MANAGE_AGENTS) is PermissionAuthority.SCOPED
        else None
    )
    is_manage_agents_admin = has_global_permission(user, Permission.MANAGE_AGENTS)
    is_full_admin = has_global_permission(user, Permission.FULL_ADMIN_PANEL_ACCESS)
    # delete/publish also gate on ADD_AGENTS (GATE 1); edit/share don't. Per-user, not per-row.
    holds_add_agents = (
        has_permission(user, Permission.ADD_AGENTS) is not PermissionAuthority.NONE
    )
    for snapshot, persona in zip(snapshots, personas, strict=True):
        is_editable = persona.id in editable_ids
        snapshot.permissions = persona_permissions(
            can_edit=can_edit_persona(
                user,
                persona,
                db_session,
                is_editable=is_editable,
                managed_group_ids=managed_group_ids,
                user_group_ids=user_group_ids,
            ),
            # share tracks the share guard (get_editable), broader than edit's scope gate
            can_share=is_editable,
            can_view_stats=can_view_persona_stats(
                user, persona, db_session, user_group_ids=user_group_ids
            ),
            can_delete=can_delete_persona(
                user, persona, db_session, user_group_ids=user_group_ids
            ),
            holds_add_agents=holds_add_agents,
            is_manage_agents_admin=is_manage_agents_admin,
            is_full_admin=is_full_admin,
        )


def create_update_persona(
    persona_id: int | None,
    create_persona_request: PersonaUpsertRequest,
    user: User,
    db_session: Session,
) -> FullPersonaSnapshot:
    """Higher level function than upsert_persona, although either is valid to use."""
    # Permission to actually use these is checked later

    try:
        _assert_persona_update_within_managed_scope(
            persona_id, create_persona_request, user, db_session
        )

        # Capture before upsert_persona stages the requested value: autoflush writes it
        # before update_persona_access reads the row.
        original_is_public: bool | None = (
            db_session.scalar(select(Persona.is_public).where(Persona.id == persona_id))
            if persona_id is not None
            else None
        )

        # Convert incoming string UUIDs to UUID objects for DB operations
        converted_user_file_ids = None
        if create_persona_request.user_file_ids is not None:
            try:
                converted_user_file_ids = [
                    UUID(str_id) for str_id in create_persona_request.user_file_ids
                ]
            except Exception:
                raise ValueError("Invalid user_file_ids; must be UUID strings")

        # On a create, null means none: a create can reuse a deleted agent of
        # the same name, which must not keep that agent's prompts or tools.
        creating = persona_id is None
        system_prompt = create_persona_request.system_prompt
        task_prompt = create_persona_request.task_prompt
        tool_ids = create_persona_request.tool_ids
        if creating:
            system_prompt = system_prompt or ""
            task_prompt = task_prompt or ""
            tool_ids = tool_ids or []
        persona = upsert_persona(
            persona_id=persona_id,
            user=user,
            db_session=db_session,
            description=create_persona_request.description,
            name=create_persona_request.name,
            document_set_ids=create_persona_request.document_set_ids,
            tool_ids=tool_ids,
            integration_links=create_persona_request.integrations,
            is_public=create_persona_request.is_public,
            default_model_configuration_id=create_persona_request.default_model_configuration_id,
            starter_messages=create_persona_request.starter_messages,
            system_prompt=system_prompt,
            task_prompt=task_prompt,
            datetime_aware=create_persona_request.datetime_aware,
            replace_base_system_prompt=create_persona_request.replace_base_system_prompt,
            allow_delegation=create_persona_request.allow_delegation,
            uploaded_image_id=create_persona_request.uploaded_image_id,
            icon_name=create_persona_request.icon_name,
            display_priority=create_persona_request.display_priority,
            remove_image=create_persona_request.remove_image,
            search_start_date=create_persona_request.search_start_date,
            label_ids=create_persona_request.label_ids,
            user_file_ids=converted_user_file_ids,
            commit=False,
            hierarchy_node_ids=create_persona_request.hierarchy_node_ids,
            document_ids=create_persona_request.document_ids,
        )

        versioned_update_persona_access = fetch_versioned_implementation(
            "onyx.db.persona", "update_persona_access"
        )

        versioned_update_persona_access(
            persona_id=persona.id,
            creator_user_id=user.id,
            db_session=db_session,
            acting_user=user,
            user_ids=create_persona_request.users,
            group_ids=create_persona_request.groups,
            original_is_public=original_is_public,
        )
        # A new agent is on for its creator.
        if persona_id is None:
            write_persona_preferences__no_commit(
                user.id, [persona.id], True, db_session
            )
        db_session.commit()

    except ValueError as e:
        logger.exception("Failed to create persona")
        raise OnyxError(OnyxErrorCode.BAD_REQUEST, str(e))

    # Eager-load the share relations the snapshot reads so from_model doesn't
    # lazy-load each one separately after the commit expires the instance.
    persona = db_session.scalars(
        select(Persona)
        .where(Persona.id == persona.id)
        .options(
            selectinload(Persona.user_shares)
            .selectinload(Persona__User.user)
            .options(*SKIP_USER_PERMISSIONS),
            selectinload(Persona.group_shares).selectinload(
                Persona__UserGroup.user_group
            ),
            selectinload(Persona.owner_group),
        )
    ).one()

    snapshot = FullPersonaSnapshot.from_model(persona)
    snapshot.integrations = list_persona_integration_snapshots(persona.id, db_session)
    return snapshot


def lock_persona_for_share__no_commit(persona_id: int, db_session: Session) -> None:
    """Lock the agent row before a caller reads its shares to merge them, so a
    concurrent share cannot land between the read and the write. Loaded share
    rows are dropped, so the next read sees the state after the lock."""
    persona = db_session.execute(
        select(Persona)
        .where(Persona.id == persona_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if persona is not None:
        db_session.expire(persona, ["user_shares", "group_shares"])


def update_persona_shared(
    persona_id: int,
    user_ids: list[UUID] | None,
    user: User,
    db_session: Session,
    group_ids: list[int] | None = None,
    is_public: bool | None = None,
    label_ids: list[int] | None = None,
    user_shares: dict[UUID, PersonaSharePermission] | None = None,
    group_shares: dict[int, PersonaSharePermission] | None = None,
    public_permission: PersonaSharePermission | None = None,
) -> None:
    """Simplified version of `create_update_persona` which only touches the
    accessibility rather than any of the logic (e.g. prompt, connected data sources,
    etc.). Allowed for the owner, EDITOR-level users, and admins — enforced by
    the editable fetch.

    The owner never appears in the share rows: incoming owner ids are dropped
    silently so a dialog that went stale across an ownership transfer can
    still save."""
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )

    # Org-wide visibility is an owner/admin decision. EDITOR-level sharees may edit
    # user/group shares but must not flip is_public / public_permission. Reuse the
    # delete/publish predicate so this exactly matches the `publish` projection and the
    # /public route (global MANAGE_AGENTS, owner, or owner-group) — not just FULL_ADMIN.
    if not can_delete_persona(user, persona, db_session):
        is_public = None
        public_permission = None

    owner_user_id: UUID | None = persona.user_id
    owner_group_id: int | None = persona.owner_group_id
    if user_ids is not None and owner_user_id is not None:
        user_ids = [uid for uid in user_ids if uid != owner_user_id]
    if user_shares is not None and owner_user_id is not None:
        user_shares = {
            uid: perm for uid, perm in user_shares.items() if uid != owner_user_id
        }
    if group_ids is not None and owner_group_id is not None:
        group_ids = [gid for gid in group_ids if gid != owner_group_id]
    if group_shares is not None and owner_group_id is not None:
        group_shares = {
            gid: perm for gid, perm in group_shares.items() if gid != owner_group_id
        }

    versioned_update_persona_access = fetch_versioned_implementation(
        "onyx.db.persona", "update_persona_access"
    )
    versioned_update_persona_access(
        persona_id=persona_id,
        creator_user_id=user.id,
        db_session=db_session,
        acting_user=user,
        is_public=is_public,
        user_ids=user_ids,
        group_ids=group_ids,
        user_shares=user_shares,
        group_shares=group_shares,
        public_permission=public_permission,
    )

    if label_ids is not None:
        labels = (
            db_session.query(PersonaLabel).filter(PersonaLabel.id.in_(label_ids)).all()
        )
        if len(labels) != len(label_ids):
            raise ValueError("Some label IDs were not found in the database")
        persona.labels.clear()
        persona.labels = labels

    db_session.commit()


def update_persona_public_status(
    persona_id: int,
    is_public: bool,
    db_session: Session,
    user: User,
) -> None:
    persona = fetch_persona_by_id_for_user(
        db_session=db_session, persona_id=persona_id, user=user, get_editable=True
    )
    is_owner_group_member = (
        persona.owner_group_id is not None
        and persona.owner_group_id in get_user_group_ids_for_user(db_session, user.id)
    )
    if (
        not has_global_permission(user, Permission.MANAGE_AGENTS)
        and persona.user_id != user.id
        and not is_owner_group_member
    ):
        raise ValueError("You don't have permission to modify this persona")

    persona.is_public = is_public
    mark_persona_user_files_for_sync(persona_id, db_session)
    db_session.commit()


def user_can_transfer_persona(
    persona: Persona, user: User, db_session: Session
) -> bool:
    """Only the owner may transfer; admins may transfer vacant personas."""
    if persona.user_id is not None:
        if persona.user_id == user.id:
            return True
    elif persona.owner_group_id is not None:
        if persona.owner_group_id in get_user_group_ids_for_user(db_session, user.id):
            return True
    return has_global_permission(
        user, Permission.MANAGE_AGENTS
    ) and persona_ownership_is_vacant(persona)


def _validate_transfer_target_user(target: User) -> None:
    if not target.is_active:
        raise ValueError("Ownership can only be transferred to an active user")
    if target.account_type is not None and target.account_type != AccountType.STANDARD:
        raise ValueError("Ownership cannot be transferred to bots or service accounts")


def _transfer_persona_ownership(
    persona_id: int,
    user: User,
    db_session: Session,
    new_owner_user_id: UUID | None,
    new_owner_group_id: int | None,
) -> None:
    """Shared MIT/EE transfer core. Demotes the previous owner to an EDITOR
    share row (upsert) and removes the new owner's share row, all in one
    transaction."""
    if (new_owner_user_id is None) == (new_owner_group_id is None):
        raise ValueError("Exactly one of a user or a group must be the new owner")

    persona = (
        db_session.query(Persona)
        .filter(Persona.id == persona_id, Persona.deleted.is_(False))
        .one_or_none()
    )
    if persona is None:
        raise ValueError("Agent not found")
    if persona.builtin_persona or persona.name.startswith(SLACK_BOT_PERSONA_PREFIX):
        raise ValueError("Built-in agents cannot change ownership")
    if not user_can_transfer_persona(persona, user, db_session):
        raise PermissionError("Only the owner can transfer ownership of this agent")

    prev_owner_user_id = persona.user_id
    prev_owner_group_id = persona.owner_group_id

    if new_owner_user_id is not None:
        target = (
            db_session.query(User)
            .filter(User.id == new_owner_user_id)  # ty: ignore[invalid-argument-type]
            .one_or_none()
        )
        if target is None:
            raise ValueError("New owner not found")
        _validate_transfer_target_user(target)
        if target.id == prev_owner_user_id:
            raise ValueError("This user already owns the agent")
        persona.user_id = target.id
        persona.owner_group_id = None
        # The new owner leaves the share list
        db_session.query(Persona__User).filter(
            Persona__User.persona_id == persona_id,
            Persona__User.user_id == target.id,
        ).delete(synchronize_session="fetch")
    else:
        group = (
            db_session.query(UserGroup)
            .filter(UserGroup.id == new_owner_group_id)
            .one_or_none()
        )
        if group is None:
            raise ValueError("New owner group not found")
        # A group whose deletion is already in flight would re-orphan the agent
        # as soon as its sync worker runs.
        if group.is_up_for_deletion:
            raise ValueError("New owner group is being deleted")
        # Basic/Admin ownership would make the whole org a co-owner; that's what public is
        if group.is_default:
            raise ValueError("A default system group can't own an agent")
        if group.id == prev_owner_group_id:
            raise ValueError("This group already owns the agent")
        persona.owner_group_id = group.id
        persona.user_id = None
        db_session.query(Persona__UserGroup).filter(
            Persona__UserGroup.persona_id == persona_id,
            Persona__UserGroup.user_group_id == group.id,
        ).delete(synchronize_session="fetch")

    if prev_owner_user_id is not None and prev_owner_user_id != persona.user_id:
        existing_share = (
            db_session.query(Persona__User)
            .filter(
                Persona__User.persona_id == persona_id,
                Persona__User.user_id == prev_owner_user_id,
            )
            .one_or_none()
        )
        if existing_share:
            existing_share.permission = PersonaSharePermission.EDITOR
        else:
            db_session.add(
                Persona__User(
                    persona_id=persona_id,
                    user_id=prev_owner_user_id,
                    permission=PersonaSharePermission.EDITOR,
                )
            )
    if (
        prev_owner_group_id is not None
        and prev_owner_group_id != persona.owner_group_id
    ):
        existing_group_share = (
            db_session.query(Persona__UserGroup)
            .filter(
                Persona__UserGroup.persona_id == persona_id,
                Persona__UserGroup.user_group_id == prev_owner_group_id,
            )
            .one_or_none()
        )
        if existing_group_share:
            existing_group_share.permission = PersonaSharePermission.EDITOR
        else:
            db_session.add(
                Persona__UserGroup(
                    persona_id=persona_id,
                    user_group_id=prev_owner_group_id,
                    permission=PersonaSharePermission.EDITOR,
                )
            )

    mark_persona_user_files_for_sync(persona_id, db_session)
    db_session.commit()


def transfer_persona_ownership(
    persona_id: int,
    user: User,
    db_session: Session,
    new_owner_user_id: UUID | None = None,
    new_owner_group_id: int | None = None,
) -> None:
    """Move ownership to a single user. Group targets are EE-only (versioned
    override in ee.onyx.db.persona)."""
    if new_owner_group_id is not None:
        raise NotImplementedError("Onyx MIT does not support group ownership")
    _transfer_persona_ownership(
        persona_id=persona_id,
        user=user,
        db_session=db_session,
        new_owner_user_id=new_owner_user_id,
        new_owner_group_id=None,
    )


def remove_user_from_persona_shares(
    persona_id: int,
    user: User,
    db_session: Session,
) -> None:
    """Self-service removal from a persona's share list. Owners can't leave
    their own agent; not gated on edit access so viewers can leave too."""
    persona = db_session.query(Persona).filter(Persona.id == persona_id).one_or_none()
    if persona is None or persona.deleted:
        raise ValueError("Agent not found")
    if persona.user_id == user.id:
        raise ValueError("The owner cannot remove themselves from their own agent")
    deleted_count = (
        db_session.query(Persona__User)
        .filter(
            Persona__User.persona_id == persona_id,
            Persona__User.user_id == user.id,
        )
        .delete(synchronize_session="fetch")
    )
    if not deleted_count:
        raise ValueError("You are not in this agent's share list")
    mark_persona_user_files_for_sync(persona_id, db_session)
    db_session.commit()


def _build_persona_filters(
    stmt: Select[tuple[Persona]],
    include_default: bool,
    include_slack_bot_personas: bool,
    include_deleted: bool,
) -> Select[tuple[Persona]]:
    """Filters which Personas are included in the query.

    Args:
        stmt: The base query to filter.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        The modified query with the filters applied.
    """
    if not include_default:
        stmt = stmt.where(Persona.builtin_persona.is_(False))
    if not include_slack_bot_personas:
        stmt = stmt.where(not_(Persona.name.startswith(SLACK_BOT_PERSONA_PREFIX)))
    if not include_deleted:
        stmt = stmt.where(Persona.deleted.is_(False))
    return stmt


def has_custom_personas(db_session: Session) -> bool:
    """An agent someone in the workspace made: not built in, not a Slack bot's,
    not deleted."""
    stmt = _build_persona_filters(
        select(Persona),
        include_default=False,
        include_slack_bot_personas=False,
        include_deleted=False,
    )
    return bool(db_session.scalar(select(stmt.exists())))


def _user_may_view_persona_owner_email(user: User, persona: Persona) -> bool:
    """Owner email is PII — only the persona's owner or an admin may see it."""
    return (
        has_global_permission(user, Permission.MANAGE_AGENTS)
        or persona.user_id == user.id
    )


def get_minimal_persona_snapshots_for_user(
    user: User,
    db_session: Session,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> list[MinimalPersonaSnapshot]:
    stmt = select(Persona)
    stmt = _add_user_filters(stmt, user, get_editable)
    stmt = _build_persona_filters(
        stmt, include_default, include_slack_bot_personas, include_deleted
    )
    stmt = stmt.options(
        selectinload(Persona.tools),
        selectinload(Persona.labels),
        selectinload(Persona.document_sets).options(*DOCUMENT_SET_SUMMARY_LOADS),
        selectinload(Persona.hierarchy_nodes),
        selectinload(Persona.attached_documents).selectinload(
            Document.parent_hierarchy_node
        ),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
        # groups feeds the per-agent edit affordance (persona_edit_within_scope);
        # eager-load it so stamping the page's permissions isn't an N+1.
        selectinload(Persona.groups),
        selectinload(Persona.owner_group),
        selectinload(Persona.user_shares),
        selectinload(Persona.group_shares),
    )
    results = db_session.scalars(stmt).all()
    user_group_ids = get_user_group_ids_for_user(db_session, user.id)
    snapshots = [
        MinimalPersonaSnapshot.from_model(
            persona,
            user_permission=get_persona_access_level(persona, user, user_group_ids),
            include_owner_email=_user_may_view_persona_owner_email(user, persona),
        )
        for persona in results
    ]
    stamp_persona_permissions(snapshots, results, user, db_session, user_group_ids)
    return snapshots


def get_persona_snapshots_for_user(
    user: User,
    db_session: Session,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> list[PersonaSnapshot]:
    stmt = select(Persona)
    stmt = _add_user_filters(stmt, user, get_editable)
    stmt = _build_persona_filters(
        stmt, include_default, include_slack_bot_personas, include_deleted
    )
    stmt = stmt.options(
        selectinload(Persona.tools),
        selectinload(Persona.hierarchy_nodes),
        selectinload(Persona.attached_documents).selectinload(
            Document.parent_hierarchy_node
        ),
        selectinload(Persona.labels),
        selectinload(Persona.document_sets).options(*DOCUMENT_SET_SUMMARY_LOADS),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.user_files),
        selectinload(Persona.users).options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.groups),
        selectinload(Persona.owner_group),
        selectinload(Persona.user_shares)
        .selectinload(Persona__User.user)
        .options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.group_shares).selectinload(Persona__UserGroup.user_group),
    )

    results = db_session.scalars(stmt).all()
    snapshots = [PersonaSnapshot.from_model(persona) for persona in results]
    user_group_ids = get_user_group_ids_for_user(db_session, user.id)
    stamp_persona_permissions(snapshots, results, user, db_session, user_group_ids)
    return snapshots


def get_admin_agent_list(
    user: User, db_session: Session, get_editable: bool
) -> list[AdminAgentListItem]:
    """Every agent the user may see, or may edit, without the share rows: a
    large workspace has many more of them than agents."""
    stmt = _build_persona_filters(
        _add_user_filters(select(Persona), user, get_editable),
        include_default=True,
        include_slack_bot_personas=False,
        include_deleted=False,
    ).options(
        load_only(
            Persona.user_id,
            Persona.owner_group_id,
            Persona.name,
            Persona.description,
            Persona.is_public,
            Persona.installation_policy,
            Persona.builtin_persona,
            Persona.display_priority,
            Persona.uploaded_image_id,
            Persona.icon_name,
        ),
        selectinload(Persona.owner_group).load_only(UserGroup.name),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
        # The permission stamp reads the groups of each agent.
        selectinload(Persona.groups).load_only(UserGroup.id),
    )
    stmt = stmt.order_by(Persona.id)
    personas = db_session.scalars(stmt).all()
    user_shared_ids = set(
        db_session.scalars(
            select(Persona__User.persona_id)
            .where(Persona__User.persona_id.in_([persona.id for persona in personas]))
            .distinct()
        ).all()
    )

    def sharing_status(persona: Persona) -> PersonaSharingStatus:
        if persona.is_public:
            return PersonaSharingStatus.PUBLIC
        if (
            persona.groups
            or persona.owner_group_id is not None
            or persona.id in user_shared_ids
        ):
            return PersonaSharingStatus.SHARED
        return PersonaSharingStatus.PRIVATE

    items = [
        AdminAgentListItem.from_model(persona, sharing_status(persona))
        for persona in personas
    ]
    user_group_ids = get_user_group_ids_for_user(db_session, user.id)
    stamp_persona_permissions(items, personas, user, db_session, user_group_ids)
    return items


def get_persona_count_for_user(
    user: User,
    db_session: Session,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> int:
    """Counts the total number of personas accessible to the user.

    Args:
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        db_session: Database session for executing queries.
        get_editable: If True, only returns personas the user can edit.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        Total count of personas matching the filters and user permissions.
    """
    stmt = _build_persona_base_query(
        user=user,
        get_editable=get_editable,
        include_default=include_default,
        include_slack_bot_personas=include_slack_bot_personas,
        include_deleted=include_deleted,
    )
    # Convert to count query.
    count_stmt = stmt.with_only_columns(func.count(func.distinct(Persona.id))).order_by(
        None
    )
    return db_session.scalar(count_stmt) or 0


def get_minimal_persona_snapshots_paginated(
    user: User,
    db_session: Session,
    page_num: int,
    page_size: int,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> list[MinimalPersonaSnapshot]:
    """Gets a single page of minimal persona snapshots with ordering.

    Personas are ordered by display_priority (ASC, nulls last) then by ID (ASC
    distance from 0).

    Args:
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        db_session: Database session for executing queries.
        page_num: Zero-indexed page number (e.g., 0 for the first page).
        page_size: Number of items per page.
        get_editable: If True, only returns personas the user can edit.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        List of MinimalPersonaSnapshot objects for the requested page, ordered
        by display_priority (nulls last) then ID.
    """
    stmt = _get_paginated_persona_query(
        user,
        page_num,
        page_size,
        get_editable,
        include_default,
        include_slack_bot_personas,
        include_deleted,
    )
    # Do eager loading of columns we know MinimalPersonaSnapshot.from_model will
    # need.
    stmt = stmt.options(
        selectinload(Persona.tools),
        selectinload(Persona.hierarchy_nodes),
        selectinload(Persona.attached_documents).selectinload(
            Document.parent_hierarchy_node
        ),
        selectinload(Persona.labels),
        selectinload(Persona.document_sets).options(*DOCUMENT_SET_SUMMARY_LOADS),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
        # groups feeds the per-agent edit affordance (persona_edit_within_scope);
        # eager-load it so stamping the page's permissions isn't an N+1.
        selectinload(Persona.groups),
        selectinload(Persona.owner_group),
        selectinload(Persona.user_shares),
        selectinload(Persona.group_shares),
    )

    results = db_session.scalars(stmt).all()
    user_group_ids = get_user_group_ids_for_user(db_session, user.id)
    snapshots = [
        MinimalPersonaSnapshot.from_model(
            persona,
            user_permission=get_persona_access_level(persona, user, user_group_ids),
            include_owner_email=_user_may_view_persona_owner_email(user, persona),
        )
        for persona in results
    ]
    stamp_persona_permissions(snapshots, results, user, db_session, user_group_ids)
    return snapshots


def get_persona_snapshots_paginated(
    user: User,
    db_session: Session,
    page_num: int,
    page_size: int,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> list[PersonaSnapshot]:
    """Gets a single page of persona snapshots (admin view) with ordering.

    Personas are ordered by display_priority (ASC, nulls last) then by ID (ASC
    distance from 0).

    This function returns PersonaSnapshot objects which contain more detailed
    information than MinimalPersonaSnapshot, used for admin views.

    Args:
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        db_session: Database session for executing queries.
        page_num: Zero-indexed page number (e.g., 0 for the first page).
        page_size: Number of items per page.
        get_editable: If True, only returns personas the user can edit.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        List of PersonaSnapshot objects for the requested page, ordered by
        display_priority (nulls last) then ID.
    """
    stmt = _get_paginated_persona_query(
        user,
        page_num,
        page_size,
        get_editable,
        include_default,
        include_slack_bot_personas,
        include_deleted,
    )
    # Do eager loading of columns we know PersonaSnapshot.from_model will need.
    stmt = stmt.options(
        selectinload(Persona.tools),
        selectinload(Persona.hierarchy_nodes),
        selectinload(Persona.attached_documents).selectinload(
            Document.parent_hierarchy_node
        ),
        selectinload(Persona.labels),
        selectinload(Persona.document_sets).options(*DOCUMENT_SET_SUMMARY_LOADS),
        selectinload(Persona.user).options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.user_files),
        selectinload(Persona.users).options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.groups),
        selectinload(Persona.owner_group),
        selectinload(Persona.user_shares)
        .selectinload(Persona__User.user)
        .options(*SKIP_USER_PERMISSIONS),
        selectinload(Persona.group_shares).selectinload(Persona__UserGroup.user_group),
    )

    results = db_session.scalars(stmt).all()
    snapshots = [PersonaSnapshot.from_model(persona) for persona in results]
    user_group_ids = get_user_group_ids_for_user(db_session, user.id)
    stamp_persona_permissions(snapshots, results, user, db_session, user_group_ids)
    return snapshots


def _get_paginated_persona_query(
    user: User,
    page_num: int,
    page_size: int,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> Select[tuple[Persona]]:
    """Builds a paginated query on personas ordered on display_priority and id.

    Personas are ordered by display_priority (ASC, nulls last) then by ID (ASC
    distance from 0) to match the frontend personaComparator() logic.

    Args:
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        page_num: Zero-indexed page number (e.g., 0 for the first page).
        page_size: Number of items per page.
        get_editable: If True, only returns personas the user can edit.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        SQLAlchemy Select statement with all filters, ordering, and pagination
        applied.
    """
    stmt = _build_persona_base_query(
        user=user,
        get_editable=get_editable,
        include_default=include_default,
        include_slack_bot_personas=include_slack_bot_personas,
        include_deleted=include_deleted,
    )
    # Add the abs(id) expression to the SELECT list (required for DISTINCT +
    # ORDER BY).
    stmt = stmt.add_columns(func.abs(Persona.id).label("abs_id"))
    # Apply ordering.
    stmt = stmt.order_by(
        Persona.display_priority.asc().nullslast(),
        func.abs(Persona.id).asc(),
    )
    # Apply pagination.
    stmt = stmt.offset(page_num * page_size).limit(page_size)
    return stmt


def _build_persona_base_query(
    user: User,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> Select[tuple[Persona]]:
    """Builds a base persona query with all user and persona filters applied.

    This helper constructs a filtered query that can then be customized for
    counting, pagination, or full retrieval.

    Args:
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        get_editable: If True, only returns personas the user can edit.
        include_default: If True, includes builtin/default personas.
        include_slack_bot_personas: If True, includes Slack bot personas.
        include_deleted: If True, includes deleted personas.

    Returns:
        SQLAlchemy Select statement with all filters applied.
    """
    stmt = select(Persona)
    stmt = _add_user_filters(stmt, user, get_editable)
    stmt = _build_persona_filters(
        stmt, include_default, include_slack_bot_personas, include_deleted
    )
    return stmt


def get_raw_personas_for_user(
    user: User,
    db_session: Session,
    get_editable: bool = True,
    include_default: bool = True,
    include_slack_bot_personas: bool = False,
    include_deleted: bool = False,
) -> Sequence[Persona]:
    stmt = _build_persona_base_query(
        user, get_editable, include_default, include_slack_bot_personas, include_deleted
    )
    return db_session.scalars(stmt).all()


def mark_persona_as_deleted(
    persona_id: int,
    user: User | None,
    db_session: Session,
) -> None:
    persona = get_persona_by_id(persona_id=persona_id, user=user, db_session=db_session)
    # Built-ins are ownerless and readable by everyone, so the ownership check above
    # always admits them — guard the delete itself or any caller can tombstone the
    # default assistant.
    if persona.builtin_persona:
        raise ValueError("Built-in agents cannot be deleted")
    persona.deleted = True
    affected_file_ids = [uf.id for uf in persona.user_files]
    if affected_file_ids:
        _mark_files_need_persona_sync(db_session, affected_file_ids)
    db_session.commit()


def mark_persona_as_not_deleted(
    persona_id: int,
    user: User,
    db_session: Session,
) -> None:
    persona = get_persona_by_id(
        persona_id=persona_id, user=user, db_session=db_session, include_deleted=True
    )
    if not persona.deleted:
        raise ValueError(f"Persona with ID {persona_id} is not deleted.")
    persona.deleted = False
    affected_file_ids = [uf.id for uf in persona.user_files]
    if affected_file_ids:
        _mark_files_need_persona_sync(db_session, affected_file_ids)
    db_session.commit()


def update_personas_display_priority(
    display_priority_map: dict[int, int],
    db_session: Session,
    user: User,
    commit_db_txn: bool = False,
) -> None:
    """Updates the display priorities of the specified Personas.

    Args:
        display_priority_map: A map of persona IDs to intended display
            priorities.
        db_session: Database session for executing queries.
        user: The user to filter personas for. If None and auth is disabled,
            assumes the user is an admin. Otherwise, if None shows only public
            personas.
        commit_db_txn: If True, commits the database transaction after
            updating the display priorities. Defaults to False.

    Raises:
        ValueError: The caller tried to update a persona for which the user does
            not have access.
    """
    # No-op to save a query if it is not necessary.
    if len(display_priority_map) == 0:
        return

    personas = get_raw_personas_for_user(
        user,
        db_session,
        get_editable=False,
        include_default=True,
        include_slack_bot_personas=True,
        include_deleted=True,
    )
    available_personas_map: dict[int, Persona] = {
        persona.id: persona for persona in personas
    }

    for persona_id, priority in display_priority_map.items():
        if persona_id not in available_personas_map:
            raise ValueError(
                f"Invalid persona ID provided: Persona with ID {persona_id} was not found for this user."
            )

        available_personas_map[persona_id].display_priority = priority

    if commit_db_txn:
        db_session.commit()


def mark_persona_user_files_for_sync(
    persona_id: int,
    db_session: Session,
) -> None:
    """When persona sharing changes, mark all of its user files for sync
    so that their ACLs get updated in the vector DB."""
    persona = (
        db_session.query(Persona)
        .options(selectinload(Persona.user_files))
        .filter(Persona.id == persona_id)
        .first()
    )
    if not persona:
        return
    file_ids = [uf.id for uf in persona.user_files]
    _mark_files_need_persona_sync(db_session, file_ids)


def _mark_files_need_persona_sync(
    db_session: Session,
    user_file_ids: list[UUID],
) -> None:
    """Flag the given UserFile rows so the background sync task picks them up
    and updates their persona metadata in the vector DB."""
    if not user_file_ids:
        return
    db_session.query(UserFile).filter(UserFile.id.in_(user_file_ids)).update(
        {UserFile.needs_persona_sync: True},
        synchronize_session=False,
    )


def lock_persona_for_save__no_commit(persona_id: int, db_session: Session) -> None:
    """Serializes the saves of one agent until the transaction ends, also its
    persona__integration rows. Read the stored values after this, so a save
    does not put back values that another save changed."""
    db_session.execute(
        select(Persona.id)
        .where(Persona.id == persona_id)
        .with_for_update(key_share=True)
    )


def upsert_persona(
    user: User | None,
    name: str,
    description: str,
    starter_messages: list[StarterMessage] | None,
    # Embedded prompt fields
    system_prompt: str | None,
    task_prompt: str | None,
    datetime_aware: bool | None,
    is_public: bool | None,
    db_session: Session,
    default_model_configuration_id: int | None = None,
    document_set_ids: list[int] | None = None,
    tool_ids: list[int] | None = None,
    integration_links: list[PersonaIntegrationLink] | None = None,
    persona_id: int | None = None,
    commit: bool = True,
    uploaded_image_id: str | None = None,
    icon_name: str | None = None,
    display_priority: int | None = None,
    remove_image: bool | None = None,
    search_start_date: datetime | None = None,
    builtin_persona: bool = False,
    installation_policy: PluginInstallationPolicy | None = None,
    label_ids: list[int] | None = None,
    user_file_ids: list[UUID] | None = None,
    hierarchy_node_ids: list[int] | None = None,
    document_ids: list[str] | None = None,
    replace_base_system_prompt: bool = False,
    allow_delegation: bool | None = None,
) -> Persona:
    """
    NOTE: This operation cannot update persona configuration options that
    are core to the persona, such as its display priority and
    whether or not the assistant is a built-in / default assistant
    """

    # Only a create that lands on a deleted same-name row recycles it; editing by id must
    # not reach a deleted agent.
    recycling_deleted = False

    if persona_id is not None:
        existing_persona = db_session.query(Persona).filter_by(id=persona_id).first()
    else:
        existing_persona = _get_persona_by_name(
            persona_name=name, user=user, db_session=db_session
        )

        # Check for duplicate names when creating new personas
        # Deleted personas are allowed to be overwritten
        if existing_persona and not existing_persona.deleted:
            raise ValueError(
                f"Assistant with name '{name}' already exists. Please rename your assistant."
            )
        recycling_deleted = existing_persona is not None

    if existing_persona and user:
        # this checks if the user has permission to edit the persona
        # will raise an Exception if the user does not have permission
        # Skip check if user is None (system/admin operation)
        existing_persona = fetch_persona_by_id_for_user(
            db_session=db_session,
            persona_id=existing_persona.id,
            user=user,
            get_editable=True,
            include_deleted=recycling_deleted,
        )

    if existing_persona is not None and (
        integration_links is not None or tool_ids is not None
    ):
        lock_persona_for_save__no_commit(existing_persona.id, db_session)

    # Built-in tools stay on persona__tool. An old custom or MCP tool id adds
    # its integration; old rows of those tools stay as they are.
    tools = None
    legacy_links: list[PersonaIntegrationLink] = []
    if tool_ids is not None:
        requested = db_session.query(Tool).filter(Tool.id.in_(tool_ids)).all()
        if not requested and tool_ids:
            raise ValueError("Tools not found")
        legacy_links = legacy_tool_integration_links(
            [tool for tool in requested if tool.in_code_tool_id is None], db_session
        )
        tools = [tool for tool in requested if tool.in_code_tool_id is not None]
        if existing_persona is not None:
            tools += [
                tool for tool in existing_persona.tools if tool.in_code_tool_id is None
            ]

    # Fetch and attach document_sets by IDs
    document_sets = None
    if document_set_ids is not None:
        document_sets = (
            db_session.query(DocumentSet)
            .filter(DocumentSet.id.in_(document_set_ids))
            .all()
        )
        if len(document_sets) != len(set(document_set_ids)):
            raise ValueError("document_sets not found")

    # Editors may only ATTACH knowledge they can access themselves; anything
    # already attached survives an update, but once removed it can't be
    # re-added by someone without access (ENG-4180).
    knowledge_guard_applies: bool = user is not None and not has_global_permission(
        user, Permission.MANAGE_AGENTS
    )
    if document_set_ids is not None and knowledge_guard_applies and user is not None:
        existing_set_ids = (
            {ds.id for ds in existing_persona.document_sets}
            if existing_persona
            else set()
        )
        added_set_ids = set(document_set_ids) - existing_set_ids
        if added_set_ids:
            accessible_set_ids = filter_document_set_ids_by_user_access(
                db_session, list(added_set_ids), user
            )
            if added_set_ids - accessible_set_ids:
                raise ValueError("Cannot attach document sets you don't have access to")

    # Fetch and attach user_files by IDs
    user_files = None
    if user_file_ids is not None:
        user_files = (
            db_session.query(UserFile).filter(UserFile.id.in_(user_file_ids)).all()
        )
        if len(user_files) != len(set(user_file_ids)):
            raise ValueError("user_files not found")

        # Editors may only attach files they own (admins bypass)
        if knowledge_guard_applies and user is not None:
            existing_file_ids = (
                {uf.id for uf in existing_persona.user_files}
                if existing_persona
                else set()
            )
            for user_file in user_files:
                if (
                    user_file.id not in existing_file_ids
                    and user_file.user_id != user.id
                ):
                    raise ValueError("Cannot attach files you don't own")

    labels = None
    if label_ids is not None:
        labels = (
            db_session.query(PersonaLabel).filter(PersonaLabel.id.in_(label_ids)).all()
        )
        if len(labels) != len(label_ids):
            raise ValueError("Some label IDs were not found in the database")

    # Fetch and attach hierarchy_nodes by IDs
    hierarchy_nodes = None
    if hierarchy_node_ids is not None:
        hierarchy_nodes = (
            db_session.query(HierarchyNode)
            .filter(HierarchyNode.id.in_(hierarchy_node_ids))
            .all()
        )
        if len(hierarchy_nodes) != len(set(hierarchy_node_ids)):
            raise ValueError("hierarchy_nodes not found")

    if hierarchy_node_ids is not None and knowledge_guard_applies and user is not None:
        existing_node_ids = (
            {node.id for node in existing_persona.hierarchy_nodes}
            if existing_persona
            else set()
        )
        added_node_ids = set(hierarchy_node_ids) - existing_node_ids
        if added_node_ids:
            accessible_node_ids = filter_accessible_hierarchy_node_ids(
                db_session,
                list(added_node_ids),
                user.email,
                get_user_external_group_ids(db_session, user),
                user_id=user.id,
            )
            if added_node_ids - accessible_node_ids:
                raise ValueError(
                    "Cannot attach hierarchy nodes you don't have access to"
                )

    # Fetch and attach documents by IDs, filtering for access permissions
    attached_documents = None
    if document_ids is not None:
        user_email = user.email if user else None
        external_group_ids = (
            get_user_external_group_ids(db_session, user) if user else []
        )
        attached_documents = get_accessible_documents_by_ids(
            db_session=db_session,
            document_ids=document_ids,
            user_email=user_email,
            external_group_ids=external_group_ids,
            user_id=user.id if user else None,
            prior_emails=user.prior_emails if user else None,
        )
        if not attached_documents and document_ids:
            raise ValueError("documents not found or not accessible")

    # A tool must be available when a save adds it. A tool that the agent
    # already has stays, also one that became unavailable since.
    stored_tool_ids = (
        {tool.id for tool in existing_persona.tools} if existing_persona else set()
    )
    added_tools = [tool for tool in tools or [] if tool.id not in stored_tool_ids]
    if added_tools:
        if user_files is not None:
            files_after_save: Sequence[UserFile] = user_files
        elif existing_persona is not None:
            # An update that omits user_file_ids keeps the agent's saved files.
            files_after_save = existing_persona.user_files
        else:
            files_after_save = ()
        validate_persona_tools(added_tools, db_session, files_after_save)

    if existing_persona:
        # Built-in personas can only be updated through YAML configuration.
        # This ensures that core system personas are not modified unintentionally.
        if existing_persona.builtin_persona and not builtin_persona:
            raise ValueError("Cannot update builtin persona with non-builtin.")

        # The following update excludes `default`, `built-in`, and display priority.
        # Display priority is handled separately in the `display-priority` endpoint.
        # `default` and `built-in` properties can only be set when creating a persona.
        existing_persona.name = name
        existing_persona.description = description
        existing_persona.default_model_configuration_id = default_model_configuration_id
        existing_persona.starter_messages = starter_messages
        existing_persona.deleted = False  # Un-delete if previously deleted
        # Publishing (org-wide public) is owner-or-admin — matches the share route and the
        # publish projection. An editor-shared user may edit content but not flip an agent
        # they don't own to public; the change is silently dropped.
        if is_public is not None and (
            user is None or can_delete_persona(user, existing_persona, db_session)
        ):
            existing_persona.is_public = is_public
        if remove_image or uploaded_image_id:
            existing_persona.uploaded_image_id = uploaded_image_id
        existing_persona.icon_name = icon_name
        existing_persona.search_start_date = search_start_date
        if label_ids is not None:
            existing_persona.labels.clear()
            existing_persona.labels = labels or []
        # Policy changes are curator/admin-only (ENG-4179): shared editors
        # saving the form must never flip it, so non-privileged updates
        # silently preserve the stored value.
        user_can_set_admin_flags = user is None or has_global_permission(
            user, Permission.MANAGE_AGENTS
        )
        if installation_policy is not None and user_can_set_admin_flags:
            existing_persona.installation_policy = installation_policy
        # Update embedded prompt fields if provided
        if system_prompt is not None:
            existing_persona.system_prompt = system_prompt
        if task_prompt is not None:
            existing_persona.task_prompt = task_prompt
        if datetime_aware is not None:
            existing_persona.datetime_aware = datetime_aware
        existing_persona.replace_base_system_prompt = replace_base_system_prompt
        if allow_delegation is not None or recycling_deleted:
            existing_persona.allow_delegation = bool(allow_delegation)

        # Do not delete any associations manually added unless
        # a new updated list is provided
        if document_sets is not None:
            existing_persona.document_sets.clear()
            existing_persona.document_sets = document_sets or []

        # Note: prompts are now embedded in personas - no separate prompts relationship

        if tools is not None:
            existing_persona.tools = tools or []

        if user_file_ids is not None:
            old_file_ids = {uf.id for uf in existing_persona.user_files}
            new_file_ids = {uf.id for uf in (user_files or [])}
            affected_file_ids = old_file_ids | new_file_ids
            existing_persona.user_files.clear()
            existing_persona.user_files = user_files or []
            if affected_file_ids:
                _mark_files_need_persona_sync(db_session, list(affected_file_ids))

        if hierarchy_node_ids is not None:
            existing_persona.hierarchy_nodes.clear()
            existing_persona.hierarchy_nodes = hierarchy_nodes or []

        if document_ids is not None:
            existing_persona.attached_documents.clear()
            existing_persona.attached_documents = attached_documents or []

        # We should only update display priority if it is not already set
        if existing_persona.display_priority is None:
            existing_persona.display_priority = display_priority

        persona = existing_persona

    else:
        # Create new persona - prompt configuration will be set separately if needed
        new_persona = Persona(
            id=persona_id,
            user_id=user.id if user else None,
            is_public=(is_public if is_public is not None else True),
            name=name,
            description=description,
            builtin_persona=builtin_persona,
            system_prompt=system_prompt or "",
            task_prompt=task_prompt or "",
            datetime_aware=(datetime_aware if datetime_aware is not None else True),
            replace_base_system_prompt=replace_base_system_prompt,
            allow_delegation=bool(allow_delegation),
            document_sets=document_sets or [],
            default_model_configuration_id=default_model_configuration_id,
            starter_messages=starter_messages,
            tools=tools or [],
            uploaded_image_id=uploaded_image_id,
            icon_name=icon_name,
            display_priority=display_priority,
            search_start_date=search_start_date,
            installation_policy=(
                installation_policy or PluginInstallationPolicy.AVAILABLE
            ),
            user_files=user_files or [],
            labels=labels or [],
            hierarchy_nodes=hierarchy_nodes or [],
            attached_documents=attached_documents or [],
        )
        db_session.add(new_persona)
        if user_files:
            _mark_files_need_persona_sync(db_session, [uf.id for uf in user_files])
        persona = new_persona
    if persona.allow_delegation and not persona.description.strip():
        if allow_delegation:
            raise ValueError("An agent that Onyx can call needs a description.")
        # A client that does not send the setting, such as Terraform, cleared
        # the description: Onyx can no longer call the agent.
        persona.allow_delegation = False
    # flush the session so that the persona has an ID
    db_session.flush()
    if integration_links is not None or tool_ids is not None:
        _write_persona_integrations(
            persona.id, user, integration_links, legacy_links, db_session
        )
    if commit:
        db_session.commit()

    return persona


def _write_persona_integrations(
    persona_id: int,
    user: User | None,
    integration_links: list[PersonaIntegrationLink] | None,
    legacy_links: list[PersonaIntegrationLink],
    db_session: Session,
) -> None:
    """Write the integration links of an agent. An integration that is new
    on the agent must be one the user has access to. With no
    ``integration_links``, the old tool ids replace the links of the
    integrations that have a custom tool or an old MCP tool. A link whose MCP
    tool selection did not change keeps its settings."""
    stored = list_persona_link_settings(db_session, persona_id)
    existing = set(stored)
    if integration_links is not None:
        links = list(integration_links)
    else:
        legacy_ids = {link.integration_id for link in legacy_links}
        selected: dict[int, set[int]] = {}
        for integration_id, _, action_id, is_selected in list_persona_mcp_tools(
            persona_id, db_session
        ):
            action_ids = selected.setdefault(integration_id, set())
            if is_selected and action_id is not None:
                action_ids.add(action_id)
        requested = {
            link.integration_id: {
                action_id
                for action_id, value in link.action_settings.actions.items()
                if value is not LinkValue.BLOCKED
            }
            for link in legacy_links
        }
        openapi_integrations = {
            integration.id
            for _, integration in list_persona_openapi_tools(persona_id, db_session)
        }
        changed_mcp = {
            integration_id
            for integration_id, names in selected.items()
            if integration_id in requested and requested[integration_id] != names
        }
        dropped = (openapi_integrations | selected.keys()) - legacy_ids
        links = [
            PersonaIntegrationLink(
                integration_id=integration_id, action_settings=settings
            )
            for integration_id, settings in stored.items()
            if integration_id not in dropped | changed_mcp
        ]
    linked = {link.integration_id for link in links}
    links += [link for link in legacy_links if link.integration_id not in linked]
    added = {link.integration_id for link in links} - existing
    no_access = "You do not have access to one or more of the integrations."
    if added and user is not None:
        accessible = {
            state.integration_id
            for state in load_user_integration_states([user.id], db_session, added)
        }
        if not added <= accessible:
            raise ValueError(no_access)
    if added:
        # Holds the new integrations until commit, so a concurrent delete
        # waits.
        locked = db_session.scalars(
            select(Integration.id)
            .where(Integration.id.in_(added))
            .order_by(Integration.id)
            .with_for_update(read=True, key_share=True)
        ).all()
        if len(locked) != len(added):
            raise ValueError(no_access)
    write_persona_integration_links__no_commit(persona_id, links, db_session)


_INDEXING_USER_FILE_STATUSES = frozenset(
    {UserFileStatus.PROCESSING, UserFileStatus.INDEXING}
)


def validate_persona_tools(
    tools: list[Tool],
    db_session: Session,
    user_files: Sequence[UserFile] = (),
) -> None:
    # local import to avoid circular import. DB layer should not depend on tools layer.
    from onyx.configs.app_configs import DISABLE_VECTOR_DB
    from onyx.tools.built_in_tools import get_built_in_tool_by_id
    from onyx.tools.tool_implementations.search.search_tool import SearchTool

    # The editor lets a user save while their files still index, and those
    # files make search available once they finish.
    own_files_indexing = not DISABLE_VECTOR_DB and any(
        user_file.status in _INDEXING_USER_FILE_STATUSES for user_file in user_files
    )
    for tool in tools:
        if tool.in_code_tool_id is not None:
            tool_cls = get_built_in_tool_by_id(tool.in_code_tool_id)
            if tool_cls is SearchTool and own_files_indexing:
                continue
            if not tool_cls.is_available(db_session):
                raise ValueError(f"Tool {tool.in_code_tool_id} is not available")


# TODO: since this gets called with every chat message, could it be more efficient to pregenerate
# a direct mapping indicating whether a user has access to a specific persona?
def get_persona_by_id(
    persona_id: int,
    user: User | None,
    db_session: Session,
    include_deleted: bool = False,
    is_for_edit: bool = True,  # NOTE: assume true for safety
    user_group_ids: set[int] | None = None,
) -> Persona:
    persona_stmt = (
        select(Persona)
        .distinct()
        .outerjoin(Persona.groups)
        .outerjoin(Persona.users)
        .outerjoin(UserGroup.user_group_relationships)
        .where(Persona.id == persona_id)
    )

    if not include_deleted:
        persona_stmt = persona_stmt.where(Persona.deleted.is_(False))

    if (
        not user
        or has_global_permission(user, Permission.MANAGE_AGENTS)
        or (not is_for_edit and has_global_permission(user, Permission.READ_AGENTS))
    ):
        result = db_session.execute(persona_stmt)
        persona = result.scalar_one_or_none()
        if persona is None:
            raise ValueError(f"Persona with ID {persona_id} does not exist")
        return persona

    # or check if user owns persona
    or_conditions = Persona.user_id == user.id
    # Builtin/system personas are ownerless and stay reachable for everyone
    # (chat flows fetch them with this function's safe-default edit flag).
    # Other ownerless personas are vacant — admin-managed, no blanket access.
    or_conditions |= (Persona.user_id == None) & (  # noqa: E711
        Persona.builtin_persona == True  # noqa: E712
    )
    # Members of the owning group hold owner rights. Reuse a caller-supplied
    # set (the share-snapshot path already fetched it) to avoid a second query.
    owner_group_ids = (
        user_group_ids
        if user_group_ids is not None
        else get_user_group_ids_for_user(db_session, user.id)
    )
    if owner_group_ids:
        or_conditions |= Persona.owner_group_id.in_(owner_group_ids)
    if not is_for_edit:
        # if the user is in a group related to the persona
        or_conditions |= User__UserGroup.user_id == user.id
        # if the user is in the .users of the persona
        or_conditions |= User.id == user.id
        or_conditions |= Persona.is_public == True  # noqa: E712

    persona_stmt = persona_stmt.where(or_conditions)
    result = db_session.execute(persona_stmt)
    persona = result.scalar_one_or_none()
    if persona is None:
        raise ValueError(
            f"Persona with ID {persona_id} does not exist or does not belong to user"
        )
    return persona


def get_personas_by_ids(
    persona_ids: list[int], db_session: Session, for_update: bool = False
) -> Sequence[Persona]:
    """WARNING: Unsafe, can fetch personas from all users."""
    if not persona_ids:
        return []
    stmt = select(Persona).where(Persona.id.in_(persona_ids))
    if for_update:
        # Ordered so overlapping requests lock in the same order. FOR NO KEY UPDATE
        # keeps FK takers, like a new chat session on the agent, unblocked.
        stmt = (
            stmt.order_by(Persona.id)
            .execution_options(populate_existing=True)
            .with_for_update(key_share=True)
        )
    return db_session.scalars(stmt).all()


def get_assistant_labels(db_session: Session) -> list[PersonaLabel]:
    return db_session.query(PersonaLabel).all()


def create_assistant_label(db_session: Session, name: str) -> PersonaLabel:
    label = PersonaLabel(name=name)
    db_session.add(label)
    db_session.commit()
    return label


def update_persona_label(
    label_id: int,
    label_name: str,
    db_session: Session,
) -> None:
    persona_label = (
        db_session.query(PersonaLabel).filter(PersonaLabel.id == label_id).one_or_none()
    )
    if persona_label is None:
        raise ValueError(f"Persona label with ID {label_id} does not exist")
    persona_label.name = label_name
    db_session.commit()


def delete_persona_label(label_id: int, db_session: Session) -> None:
    db_session.query(PersonaLabel).filter(PersonaLabel.id == label_id).delete()
    db_session.commit()


def get_default_assistant(db_session: Session) -> Persona | None:
    """Fetch the default assistant (persona with builtin_persona=True)."""
    return (
        db_session.query(Persona)
        .options(selectinload(Persona.tools))
        .filter(Persona.builtin_persona.is_(True))
        # NOTE: need to add this since we had prior builtin personas
        # that have since been deleted
        .filter(Persona.deleted.is_(False))
        .one_or_none()
    )


def lock_default_assistant__no_commit(db_session: Session) -> Persona:
    """Row-lock the default assistant so writers of its tool list serialize."""
    persona = db_session.scalar(
        select(Persona)
        .where(
            Persona.id == DEFAULT_PERSONA_ID,
            Persona.builtin_persona.is_(True),
            Persona.deleted.is_(False),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if persona is None:
        raise ValueError("Default assistant not found")
    return persona


def _get_selectable_tools(db_session: Session, tool_ids: Sequence[int]) -> list[Tool]:
    unique_ids = list(dict.fromkeys(tool_ids))
    tools_by_id = {
        tool.id: tool
        for tool in db_session.scalars(select(Tool).where(Tool.id.in_(unique_ids)))
    }
    tools: list[Tool] = []
    for tool_id in unique_ids:
        tool = tools_by_id.get(tool_id)
        if tool is None:
            raise ValueError(f"Tool with ID {tool_id} not found")
        # MCP servers and OpenAPI apps reach the default agent through the
        # install setting of their integration.
        if tool.in_code_tool_id is None or not should_expose_tool_to_fe(tool):
            raise ValueError(f"Tool with ID {tool_id} cannot be assigned")
        tools.append(tool)
    return tools


def _attach_default_chat_tools__no_commit(
    db_session: Session, persona: Persona, tools: Sequence[Tool]
) -> None:
    if not tools:
        return
    db_session.execute(
        insert(Persona__Tool)
        .values([{"persona_id": persona.id, "tool_id": tool.id} for tool in tools])
        .on_conflict_do_nothing()
    )


def set_default_chat_tools__no_commit(
    db_session: Session, tool_ids: Sequence[int], enabled: bool
) -> Persona:
    """Add or remove only the given tools, keeping the rest of the selection."""
    persona = lock_default_assistant__no_commit(db_session)
    if enabled:
        _attach_default_chat_tools__no_commit(
            db_session, persona, _get_selectable_tools(db_session, tool_ids)
        )
    elif tool_ids:
        db_session.execute(
            delete(Persona__Tool).where(
                Persona__Tool.persona_id == persona.id,
                Persona__Tool.tool_id.in_(
                    [tool.id for tool in _get_selectable_tools(db_session, tool_ids)]
                ),
            )
        )
    db_session.expire(persona, ["tools"])
    return persona


def update_default_assistant_configuration(
    db_session: Session,
    tool_ids: list[int] | None = None,
    system_prompt: str | None = None,
    update_system_prompt: bool = False,
) -> Persona:
    """Update only tools and system_prompt for the default assistant.

    Args:
        db_session: Database session
        tool_ids: Full list of tool IDs to enable (if None, tools are not updated)
        system_prompt: New system prompt value (None means use default)
        update_system_prompt: If True, update the system_prompt field (allows setting to None)

    Returns:
        Updated Persona object

    Raises:
        ValueError: If default assistant not found or invalid tool IDs provided
    """
    persona = lock_default_assistant__no_commit(db_session)

    if update_system_prompt:
        persona.system_prompt = (
            None if system_prompt == DEFAULT_SYSTEM_PROMPT else system_prompt
        )

    if tool_ids is not None:
        tools = _get_selectable_tools(db_session, tool_ids)
        # Core statements: an ORM collection replace fails with StaleDataError
        # when another transaction removed one of the loaded rows first.
        # Old MCP and OpenAPI rows stay for a rollback.
        db_session.execute(
            delete(Persona__Tool).where(
                Persona__Tool.persona_id == persona.id,
                Persona__Tool.tool_id.not_in([tool.id for tool in tools]),
                Persona__Tool.tool_id.in_(
                    select(Tool.id).where(Tool.in_code_tool_id.is_not(None))
                ),
            )
        )
        _attach_default_chat_tools__no_commit(db_session, persona, tools)
        db_session.expire(persona, ["tools"])

    db_session.commit()
    return persona


def get_delegated_personas_for_user(
    db_session: Session,
    user: User,
    persona_id: int | None = None,
    *,
    called_in_chat: UUID | None = None,
) -> Sequence[Persona]:
    """The agents with `allow_delegation` on that are active for the user (the
    user added them, or their setting turns them on); with `persona_id`, only
    that one; with `called_in_chat`, only those that Onyx called in that
    chat."""
    # A concurrent save can clear the description of an agent that has it on.
    stmt = select(Persona).where(
        Persona.allow_delegation.is_(True),
        Persona.deleted.is_(False),
        func.trim(Persona.description) != "",
        Persona.id.in_(get_active_persona_ids_for_user(user.id, db_session)),
    )
    if persona_id is not None:
        stmt = stmt.where(Persona.id == persona_id)
    if called_in_chat is not None:
        stmt = stmt.where(
            Persona.id.in_(
                select(ChatSession.persona_id)
                .join(ChatMessage, ChatMessage.id == ChatSession.spawned_by_message_id)
                .where(
                    ChatMessage.chat_session_id == called_in_chat,
                    ChatSession.agent_type.startswith(DELEGATED_AGENT_PREFIX),
                )
            )
        )
    stmt = _add_user_filters(stmt, user, get_editable=False).order_by(Persona.id)
    return db_session.scalars(stmt).unique().all()


def get_persona_for_chat_turn(db_session: Session, persona_id: int) -> Persona:
    return db_session.get_one(Persona, persona_id)


def user_can_access_persona(
    db_session: Session, persona_id: int, user: User, get_editable: bool = False
) -> bool:
    """Check if a user has access to a specific persona.

    Args:
        db_session: Database session
        persona_id: ID of the persona to check
        user: User to check access for
        get_editable: If True, check for edit access; if False, check for view access

    Returns:
        True if user can access the persona, False otherwise
    """
    stmt = select(Persona).where(Persona.id == persona_id, Persona.deleted.is_(False))
    stmt = _add_user_filters(stmt, user, get_editable=get_editable)
    return db_session.scalar(stmt) is not None


def get_persona_names(
    db_session: Session, persona_ids: Collection[int], user: User | None = None
) -> dict[int, str]:
    """The name of each agent of `persona_ids` that exists, deleted ones
    included; with `user`, only the agents that are not deleted and that the
    user can see."""
    if user is not None:
        stmt = select(Persona).where(
            Persona.id.in_(persona_ids), Persona.deleted.is_(False)
        )
        return {
            persona.id: persona.name
            for persona in db_session.scalars(_add_user_filters(stmt, user, False))
        }
    return dict(
        db_session.execute(
            select(Persona.id, Persona.name).where(Persona.id.in_(persona_ids))
        )
        .tuples()
        .all()
    )
