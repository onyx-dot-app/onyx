from sqlalchemy.orm import Session

from ee.onyx.db.external_perm import (
    fetch_external_groups_for_user,
    fetch_public_external_group_ids,
)
from ee.onyx.db.user_group import (
    fetch_user_groups_for_documents,
    fetch_user_groups_for_user,
)
from ee.onyx.db.user_linked_email import fetch_linked_emails
from ee.onyx.external_permissions.sync_params import get_source_perm_sync_config
from onyx.access.access import (
    _get_access_for_documents as get_access_for_documents_without_groups,
)
from onyx.access.access import _get_acl_for_user as get_acl_for_user_without_groups
from onyx.access.access import collect_user_file_access
from onyx.access.models import DocumentAccess
from onyx.access.utils import (
    prefix_external_group,
    prefix_user_email,
    prefix_user_group,
)
from onyx.db.document import (
    get_document_access_types,
    get_document_sources,
    get_documents_by_ids,
)
from onyx.db.enums import AccessType
from onyx.db.models import User, UserFile
from onyx.db.user_file import fetch_user_files_with_access_relationships
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _get_access_for_document(
    document_id: str,
    db_session: Session,
) -> DocumentAccess:
    id_to_access = _get_access_for_documents([document_id], db_session)
    if len(id_to_access) == 0:
        return DocumentAccess.build(
            user_emails=[],
            user_groups=[],
            external_user_emails=[],
            external_user_group_ids=[],
            is_public=False,
        )

    return next(iter(id_to_access.values()))


def _get_access_for_documents(
    document_ids: list[str],
    db_session: Session,
) -> dict[str, DocumentAccess]:
    non_ee_access_dict = get_access_for_documents_without_groups(
        document_ids=document_ids,
        db_session=db_session,
    )
    user_group_info: dict[str, list[str]] = dict(
        fetch_user_groups_for_documents(
            db_session=db_session,
            document_ids=document_ids,
        )
    )
    documents = get_documents_by_ids(
        db_session=db_session,
        document_ids=document_ids,
    )
    doc_id_map = {doc.id: doc for doc in documents}

    doc_id_to_source_map = get_document_sources(
        db_session=db_session,
        document_ids=document_ids,
    )

    all_public_ext_u_group_ids = set(fetch_public_external_group_ids(db_session))
    doc_id_to_access_types: dict[str, set[AccessType]] = get_document_access_types(
        db_session=db_session,
        document_ids=document_ids,
    )

    access_map = {}
    for document_id, non_ee_access in non_ee_access_dict.items():
        document = doc_id_map[document_id]
        source = doc_id_to_source_map.get(document_id)
        if source is None:
            logger.error("Document %s has no source", document_id)
            continue

        # Source ACL columns only count while a live pair of the document is
        # perm-synced. Otherwise they are stale or connector-supplied.
        is_perm_synced = any(
            access_type.is_perm_synced()
            for access_type in doc_id_to_access_types.get(document_id, set())
        )

        # A censoring-only source checks access at query time, so its perm-synced
        # documents are open at retrieval.
        perm_sync_config = get_source_perm_sync_config(source)
        is_only_censored = (
            is_perm_synced
            and perm_sync_config is not None
            and perm_sync_config.censoring_config is not None
            and perm_sync_config.doc_sync_config is None
        )

        ext_u_emails: set[str] = set()
        ext_u_groups: set[str] = set()
        if is_perm_synced:
            ext_u_emails = set(document.external_user_emails or [])
            ext_u_groups = set(document.external_user_group_ids or [])

        is_public_anywhere = (
            (is_perm_synced and document.is_public)
            or non_ee_access.is_public
            or is_only_censored
            or any(u_group in all_public_ext_u_group_ids for u_group in ext_u_groups)
        )

        # To avoid collisions of group namings between connectors, they need to be prefixed
        access_map[document_id] = DocumentAccess.build(
            user_emails=list(non_ee_access.user_emails),
            user_groups=user_group_info.get(document_id, []),
            is_public=is_public_anywhere,
            external_user_emails=list(ext_u_emails),
            external_user_group_ids=list(ext_u_groups),
        )
    return access_map


def _collect_user_file_group_names(user_file: UserFile) -> set[str]:
    """Extract user-group names from the already-loaded Persona.groups
    relationships on a UserFile (skipping deleted personas)."""
    groups: set[str] = set()
    for persona in user_file.assistants:
        if persona.deleted:
            continue
        for group in persona.groups:
            groups.add(group.name)
    return groups


def get_access_for_user_files_impl(
    user_file_ids: list[str],
    db_session: Session,
) -> dict[str, DocumentAccess]:
    """EE version: extends the MIT user file ACL with user group names
    from personas shared via user groups.

    Uses a single DB query (via fetch_user_files_with_access_relationships)
    that eagerly loads both the MIT-needed and EE-needed relationships.

    NOTE: is imported in onyx.access.access by `fetch_versioned_implementation`
    DO NOT REMOVE."""
    user_files = fetch_user_files_with_access_relationships(
        user_file_ids, db_session, eager_load_groups=True
    )
    return build_access_for_user_files_impl(user_files)


def build_access_for_user_files_impl(
    user_files: list[UserFile],
) -> dict[str, DocumentAccess]:
    """EE version: works on pre-loaded UserFile objects.
    Expects Persona.groups to be eagerly loaded.

    NOTE: is imported in onyx.access.access by `fetch_versioned_implementation`
    DO NOT REMOVE."""
    result: dict[str, DocumentAccess] = {}
    for user_file in user_files:
        if user_file.user is None:
            result[str(user_file.id)] = DocumentAccess.build(
                user_emails=[],
                user_groups=[],
                is_public=True,
                external_user_emails=[],
                external_user_group_ids=[],
            )
            continue

        emails, is_public = collect_user_file_access(user_file)
        group_names = _collect_user_file_group_names(user_file)
        result[str(user_file.id)] = DocumentAccess.build(
            user_emails=list(emails),
            user_groups=list(group_names),
            is_public=is_public,
            external_user_emails=[],
            external_user_group_ids=[],
        )
    return result


def _get_acl_for_user(user: User, db_session: Session) -> set[str]:
    """Returns a list of ACL entries that the user has access to. This is meant to be
    used downstream to filter out documents that the user does not have access to. The
    user should have access to a document if at least one entry in the document's ACL
    matches one entry in the returned set.

    NOTE: is imported in onyx.access.access by `fetch_versioned_implementation`
    DO NOT REMOVE."""
    is_anonymous = user.is_anonymous
    db_user_groups = (
        [] if is_anonymous else fetch_user_groups_for_user(db_session, user.id)
    )
    prefixed_user_groups = [
        prefix_user_group(db_user_group.name) for db_user_group in db_user_groups
    ]

    db_external_groups = (
        [] if is_anonymous else fetch_external_groups_for_user(db_session, user.id)
    )
    prefixed_external_groups = [
        prefix_external_group(db_external_group.external_user_group_id)
        for db_external_group in db_external_groups
    ]

    linked_emails = [] if is_anonymous else fetch_linked_emails(db_session, user.id)

    user_acl = set(prefixed_user_groups + prefixed_external_groups)
    user_acl.update(prefix_user_email(email) for email in linked_emails)
    user_acl.update(get_acl_for_user_without_groups(user, db_session))

    return user_acl
