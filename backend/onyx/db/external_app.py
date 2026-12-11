from sqlalchemy import select
from sqlalchemy.orm import Session

from onyx.db.enums import (
    ExternalAppType,
)
from onyx.db.models import ExternalApp
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.skills.built_in import EXTERNAL_APP_BUILT_IN_SKILL_IDS
from onyx.utils.logger import setup_logger

logger = setup_logger()


def get_external_app_by_id(
    db_session: Session,
    external_app_id: int,
) -> ExternalApp | None:
    return db_session.scalar(
        select(ExternalApp).where(ExternalApp.id == external_app_id)
    )


def get_built_in_external_app(
    db_session: Session,
    app_type: ExternalAppType,
) -> ExternalApp | None:
    """The tenant's built-in external app of the given type, or None.

    Callers expect at most one configured row for a built-in provider type.
    ``CUSTOM`` is rejected because multiple custom apps may share that type, so
    callers must identify them by ID instead.
    """
    if not app_type.is_built_in:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"get_built_in_external_app requires a built-in app type, got "
            f"'{app_type.value}'.",
        )
    stmt = select(ExternalApp).where(ExternalApp.app_type == app_type)
    return db_session.scalars(stmt).one_or_none()


def require_only_built_in_app_of_its_type(
    db_session: Session,
    app: ExternalApp,
) -> None:
    """Refuse a new app that is not a built-in type, or a second app of one
    built-in type. Its built-in skill needs no row: a user gets the skill
    through a plugin that holds the app's integration (``onyx.db.app_skill``).
    """
    other_app_id = db_session.scalar(
        select(ExternalApp.id)
        .where(ExternalApp.app_type == app.app_type, ExternalApp.id != app.id)
        .limit(1)
    )
    if other_app_id is not None:
        raise OnyxError(
            OnyxErrorCode.DUPLICATE_RESOURCE,
            f"The built-in app '{app.app_type.value}' is already configured.",
        )
    if app.app_type not in EXTERNAL_APP_BUILT_IN_SKILL_IDS:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "Only built-in external apps have a system skill.",
        )


def delete_external_app__no_commit(
    db_session: Session,
    external_app_id: int,
) -> None:
    """Delete an app. Skills of the app's plugins stay as they are. Flush
    only; the caller owns the transaction.
    """
    app = get_external_app_by_id(db_session, external_app_id)
    if app is None:
        raise OnyxError(
            OnyxErrorCode.NOT_FOUND,
            f"External app with id {external_app_id} not found.",
        )

    db_session.delete(app)
    db_session.flush()
