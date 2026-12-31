"""Pure helpers over loaded Persona share relations. Kept import-light so both
the persona db layer and the API snapshot models can use them without cycles."""

from collections import defaultdict
from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select, union_all
from sqlalchemy.orm import Session

from onyx.auth.permissions import has_global_permission
from onyx.db.enums import (
    Permission,
    PersonaAccessLevel,
    PersonaSharePermission,
    PersonaSharingStatus,
)
from onyx.db.models import (
    Persona,
    Persona__User,
    Persona__UserGroup,
    User,
    User__UserGroup,
)


def get_user_group_ids_for_user(db_session: Session, user_id: UUID) -> set[int]:
    return set(
        db_session.scalars(
            select(User__UserGroup.user_group_id).where(
                User__UserGroup.user_id == user_id
            )
        ).all()
    )


def persona_ownership_is_vacant(persona: Persona) -> bool:
    """True when no live owner holds the persona: both owner refs are NULL on
    a non-builtin persona, or the owning user is deactivated (legacy rows) or
    gone. Vacant personas are managed (and transferable) by admins. Requires
    `persona.user` loaded."""
    if persona.builtin_persona:
        return False
    if persona.user_id is not None:
        return persona.user is None or not persona.user.is_active
    return persona.owner_group_id is None


def get_own_share_permissions(
    db_session: Session,
    user_id: UUID,
    user_group_ids: Collection[int],
    persona_ids: Collection[int],
) -> dict[int, set[PersonaSharePermission]]:
    """The levels that share rows of each persona give this user, directly or
    through one of ``user_group_ids``. Personas not shared with the user are
    absent.

    A list uses this in place of ``Persona.user_shares`` and
    ``Persona.group_shares``, which hold the rows of every other person too. A
    filtered load of those relations would leave a partial list on the persona
    that a later reader in the session takes for the full one."""
    rows = db_session.execute(
        union_all(
            select(Persona__User.persona_id, Persona__User.permission).where(
                Persona__User.user_id == user_id,
                Persona__User.persona_id.in_(persona_ids),
            ),
            select(Persona__UserGroup.persona_id, Persona__UserGroup.permission).where(
                Persona__UserGroup.user_group_id.in_(user_group_ids),
                Persona__UserGroup.persona_id.in_(persona_ids),
            ),
        )
    ).tuples()
    permissions: dict[int, set[PersonaSharePermission]] = defaultdict(set)
    for persona_id, permission in rows:
        permissions[persona_id].add(permission)
    return dict(permissions)


def get_persona_ids_with_user_shares(
    db_session: Session, persona_ids: Collection[int]
) -> set[int]:
    """Which of the personas have a share row for a person."""
    return set(
        db_session.scalars(
            select(Persona__User.persona_id)
            .where(Persona__User.persona_id.in_(persona_ids))
            .distinct()
        )
    )


def get_persona_access_level(
    persona: Persona,
    user: User,
    user_group_ids: set[int],
    own_share_permissions: Collection[PersonaSharePermission] | None = None,
) -> PersonaAccessLevel | None:
    """Computed access for ``user``. OWNER outranks everything; admins report
    EDITOR on personas they don't own. Curators' group-attachment edit rights
    are not reflected here — this level drives the sharing UI, not the editable
    fetch.

    ``own_share_permissions`` is the persona's entry from
    ``get_own_share_permissions``. Without it, the levels come from the
    persona's share relations."""
    if persona.user_id == user.id or (
        persona.owner_group_id is not None and persona.owner_group_id in user_group_ids
    ):
        return PersonaAccessLevel.OWNER
    if has_global_permission(user, Permission.MANAGE_AGENTS):
        return PersonaAccessLevel.EDITOR

    if own_share_permissions is None:
        own_share_permissions = {
            share.permission
            for share in persona.user_shares
            if share.user_id == user.id
        } | {
            share.permission
            for share in persona.group_shares
            if share.user_group_id in user_group_ids
        }
    granted = set(own_share_permissions)
    if persona.is_public:
        granted.add(persona.public_permission)
    if PersonaSharePermission.EDITOR in granted:
        return PersonaAccessLevel.EDITOR
    return PersonaAccessLevel.VIEWER if granted else None


def derive_persona_sharing_status(persona: Persona) -> PersonaSharingStatus:
    """PUBLIC > SHARED > PRIVATE; group ownership alone counts as SHARED."""
    if persona.is_public:
        return PersonaSharingStatus.PUBLIC
    if (
        persona.user_shares
        or persona.group_shares
        or persona.owner_group_id is not None
    ):
        return PersonaSharingStatus.SHARED
    return PersonaSharingStatus.PRIVATE
