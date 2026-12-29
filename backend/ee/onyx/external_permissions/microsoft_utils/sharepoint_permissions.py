from collections import deque
from typing import Any

from pydantic import BaseModel

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.microsoft_utils.entra_groups import (
    EntraGroupExpansions,
    ResolvedEntraGroup,
    expand_entra_group,
    expand_entra_group_owners,
    list_nested_entra_groups,
    normalize_email,
    resolve_entra_group_id,
)
from onyx.access.models import ExternalAccess
from onyx.connectors.microsoft_utils.drive_items import DriveItemData
from onyx.connectors.microsoft_utils.graph_errors import MicrosoftGraphError
from onyx.connectors.microsoft_utils.models import (
    SharepointPrincipal,
    SharepointSecurable,
    SharepointSecurableKind,
)
from onyx.connectors.microsoft_utils.sharepoint_access import (
    SharepointGroup,
    SharepointGroupExpansion,
    SharepointPermissionCache,
)
from onyx.connectors.microsoft_utils.sharepoint_principals import (
    ENTRA_GROUP_OWNERS_SUFFIX,
    GROUP_PRINCIPAL_TYPES,
    SharepointPrincipalType,
    entra_group_owners_id,
    extract_guid,
    granting_members,
    is_public_login_name,
)
from onyx.connectors.microsoft_utils.sharepoint_rest import (
    SharepointPermissionReader,
)
from onyx.connectors.models import ConnectorStopSignal
from onyx.db.enums import HierarchyNodeType
from onyx.utils.logger import setup_logger

logger = setup_logger()


SHAREPOINT_GROUP_SCOPE_SEPARATOR = "::"
GROUP_CACHE_KEY_SEPARATOR = ":"
PUBLIC_SHARING_LINK_SCOPES = frozenset({"anonymous", "organization"})


class GroupsResult(BaseModel):
    groups_to_emails: dict[str, set[str]]
    found_public_group: bool


class DocumentGroupsResult(BaseModel):
    group_ids: set[str]
    found_public_group: bool


class _AssignedPrincipals(BaseModel):
    groups: set[SharepointGroup]
    user_emails: set[str]


def _is_public_item(
    reader: SharepointPermissionReader,
    drive_item: DriveItemData,
    treat_sharing_link_as_public: bool = False,
) -> bool:
    if not treat_sharing_link_as_public:
        return False

    try:
        scopes = reader.list_sharing_link_scopes(item=drive_item)
    except ConnectorStopSignal:
        raise
    except Exception as e:
        logger.error("Failed to check if item %s is public: %s", drive_item.id, e)
        return False
    return any(scope in PUBLIC_SHARING_LINK_SCOPES for scope in scopes)


def _get_site_scoped_group_name(site_url: str, group_name: str) -> str:
    return f"{site_url.rstrip('/')}{SHAREPOINT_GROUP_SCOPE_SEPARATOR}{group_name}"


def _assigned_group(
    reader: SharepointPermissionReader,
    site_url: str,
    principal: SharepointPrincipal,
) -> SharepointGroup | None:
    """A group principal, named the way its external group is stored. None for
    an Entra group that Entra does not know, which grants no one."""
    if principal.principal_type == SharepointPrincipalType.ENTRA_GROUP:
        if is_public_login_name(principal.login_name):
            name = principal.login_name
        elif owners_group_id := entra_group_owners_id(principal.login_name):
            name = f"{owners_group_id}{ENTRA_GROUP_OWNERS_SUFFIX}"
        else:
            group_id = resolve_entra_group_id(reader, principal.login_name)
            if group_id is None:
                logger.warning(
                    "Skipping unresolved Entra group %s", principal.login_name
                )
                return None
            name = group_id
    else:
        name = _get_site_scoped_group_name(site_url, principal.title)
    return SharepointGroup(
        login_name=principal.login_name,
        principal_type=principal.principal_type,
        name=name,
    )


def _collect_principals(
    reader: SharepointPermissionReader,
    site_url: str,
    principals: list[SharepointPrincipal],
) -> _AssignedPrincipals:
    groups: set[SharepointGroup] = set()
    user_emails: set[str] = set()
    for principal in principals:
        if principal.principal_type == SharepointPrincipalType.USER:
            if principal.user_principal_name:
                user_emails.add(normalize_email(principal.user_principal_name))
            else:
                logger.warning(
                    "User don't have a user principal name: %s", principal.login_name
                )
        elif principal.principal_type in GROUP_PRINCIPAL_TYPES:
            group = _assigned_group(reader, site_url, principal)
            if group is not None:
                groups.add(group)
    return _AssignedPrincipals(groups=groups, user_emails=user_emails)


def _get_sharepoint_groups(
    reader: SharepointPermissionReader, site_url: str, group_name: str
) -> tuple[set[SharepointGroup], set[str]]:
    users = reader.list_site_group_users(site_url=site_url, group_name=group_name)
    principals = _collect_principals(reader, site_url, users)
    return principals.groups, principals.user_emails


def _as_sharepoint_groups(groups: set[ResolvedEntraGroup]) -> set[SharepointGroup]:
    return {
        SharepointGroup(
            login_name=group.id,
            principal_type=SharepointPrincipalType.ENTRA_GROUP,
            name=group.id,
        )
        for group in groups
    }


def _get_azuread_groups(
    reader: SharepointPermissionReader,
    group_name: str,
    expansions: EntraGroupExpansions | None,
) -> tuple[set[SharepointGroup], set[str]]:
    """Wrap the shared Entra expansion in SharePoint's principal model.

    The permission cache is keyed and serialized on SharepointGroup, so the
    principal type is attached here rather than in the shared code.
    """
    nested, user_emails = expand_entra_group(reader, group_name, expansions)
    return _as_sharepoint_groups(nested), user_emails


def _get_nested_azuread_groups(
    reader: SharepointPermissionReader, group_name: str
) -> set[SharepointGroup]:
    """The groups inside an Entra group, without its users. A document's readers
    name groups, not people, so listing every member would be wasted work."""
    return _as_sharepoint_groups(list_nested_entra_groups(reader, group_name))


def _get_groups_and_members_recursively(
    reader: SharepointPermissionReader,
    site_url: str,
    groups: set[SharepointGroup],
    is_group_sync: bool = False,
    expansions: EntraGroupExpansions | None = None,
) -> GroupsResult:
    """
    Get all groups and their members recursively.
    """
    group_queue: deque[SharepointGroup] = deque(groups)
    visited_groups: set[str] = set()
    visited_group_name_to_emails: dict[str, set[str]] = {}
    found_public_group = False
    while group_queue:
        group = group_queue.popleft()
        if group.login_name in visited_groups:
            continue
        visited_groups.add(group.login_name)
        visited_group_name_to_emails[group.name] = set()
        logger.info(
            "Processing group: %s principal type: %s", group.name, group.principal_type
        )
        if group.principal_type == SharepointPrincipalType.SHAREPOINT_GROUP:
            group_info, user_emails = _get_sharepoint_groups(
                reader, site_url, group.login_name
            )
            visited_group_name_to_emails[group.name].update(user_emails)
            if group_info:
                group_queue.extend(group_info)
        if group.principal_type == SharepointPrincipalType.ENTRA_GROUP:
            try:
                # if the site is public, we have default groups assigned to it, so we return early
                if is_public_login_name(group.login_name):
                    found_public_group = True
                    if not is_group_sync:
                        return GroupsResult(
                            groups_to_emails={}, found_public_group=True
                        )
                    else:
                        # we don't want to sync public groups, so we skip them
                        continue
                if owners_group_id := entra_group_owners_id(group.login_name):
                    visited_group_name_to_emails[group.name].update(
                        expand_entra_group_owners(reader, owners_group_id)
                    )
                    continue
                group_info, user_emails = _get_azuread_groups(
                    reader, group.login_name, expansions
                )
                visited_group_name_to_emails[group.name].update(user_emails)
                if group_info:
                    group_queue.extend(group_info)
            except MicrosoftGraphError as e:
                if e.status == 404:
                    logger.warning("Group %s not found", group.login_name)
                    continue
                raise e

    return GroupsResult(
        groups_to_emails=visited_group_name_to_emails,
        found_public_group=found_public_group,
    )


def _group_cache_key(site_url: str, group: SharepointGroup) -> str:
    identity = group.login_name
    if group.principal_type == SharepointPrincipalType.SHAREPOINT_GROUP:
        identity = _get_site_scoped_group_name(site_url, identity)
    elif owners_group_id := entra_group_owners_id(identity):
        identity = f"{owners_group_id}{ENTRA_GROUP_OWNERS_SUFFIX}"
    elif guid := extract_guid(identity):
        identity = guid
    return f"{group.principal_type}{GROUP_CACHE_KEY_SEPARATOR}{identity}"


def _get_cached_group_expansion(
    reader: SharepointPermissionReader,
    site_url: str,
    group: SharepointGroup,
    permission_cache: SharepointPermissionCache,
) -> SharepointGroupExpansion:
    cache_key = _group_cache_key(site_url, group)
    cached_expansion = permission_cache.get_group_expansion(cache_key)
    if cached_expansion is not None:
        return cached_expansion

    try:
        if group.principal_type == SharepointPrincipalType.SHAREPOINT_GROUP:
            nested_groups, _ = _get_sharepoint_groups(
                reader, site_url, group.login_name
            )
        elif entra_group_owners_id(group.login_name):
            # Owners are people, never groups.
            nested_groups = set()
        else:
            nested_groups = _get_nested_azuread_groups(reader, group.login_name)
    except MicrosoftGraphError as e:
        if (
            group.principal_type != SharepointPrincipalType.ENTRA_GROUP
            or e.status != 404
        ):
            raise
        logger.warning("Group %s not found", group.login_name)
        nested_groups = set()

    expansion = SharepointGroupExpansion(nested_groups=nested_groups)
    permission_cache.set_group_expansion(cache_key, expansion)
    return expansion


def _resolve_document_groups(
    reader: SharepointPermissionReader,
    site_url: str,
    groups: set[SharepointGroup],
    permission_cache: SharepointPermissionCache,
) -> DocumentGroupsResult:
    group_queue: deque[SharepointGroup] = deque(groups)
    visited_group_keys: set[str] = set()
    group_ids: set[str] = set()

    while group_queue:
        group = group_queue.popleft()
        if is_public_login_name(group.login_name):
            return DocumentGroupsResult(group_ids=set(), found_public_group=True)

        group_ids.add(group.name)
        cache_key = _group_cache_key(site_url, group)
        if cache_key in visited_group_keys:
            continue
        visited_group_keys.add(cache_key)

        expansion = _get_cached_group_expansion(
            reader, site_url, group, permission_cache
        )
        group_queue.extend(expansion.nested_groups)

    return DocumentGroupsResult(
        group_ids=group_ids,
        found_public_group=False,
    )


def _get_external_access_from_securable(
    reader: SharepointPermissionReader,
    site_url: str,
    securable: SharepointSecurable,
    permission_cache: SharepointPermissionCache,
) -> ExternalAccess:
    assignments = reader.list_role_assignments(site_url=site_url, securable=securable)
    principals = _collect_principals(reader, site_url, granting_members(assignments))

    resolved_groups = _resolve_document_groups(
        reader,
        site_url,
        principals.groups,
        permission_cache,
    )
    if resolved_groups.found_public_group:
        return ExternalAccess(
            external_user_emails=set(),
            external_user_group_ids=set(),
            is_public=True,
        )

    group_ids = {group_name.lower() for group_name in resolved_groups.group_ids}

    logger.info("User emails: %s", len(principals.user_emails))
    logger.info("Group IDs: %s", len(group_ids))
    return ExternalAccess(
        external_user_emails=principals.user_emails,
        external_user_group_ids=group_ids,
        is_public=False,
    )


def get_external_access_from_sharepoint(
    reader: SharepointPermissionReader,
    site_url: str,
    list_id: str | None,
    drive_item: DriveItemData | None,
    site_page: dict[str, Any] | None,
    treat_sharing_link_as_public: bool = False,
    permission_cache: SharepointPermissionCache | None = None,
) -> ExternalAccess:
    permission_cache = permission_cache or SharepointPermissionCache()
    if drive_item and list_id:
        if _is_public_item(reader, drive_item, treat_sharing_link_as_public):
            logger.info("Item %s is public", drive_item.id)
            return ExternalAccess(
                external_user_emails=set(),
                external_user_group_ids=set(),
                is_public=True,
            )

        item_id = reader.get_list_item_id(item=drive_item)
        if not item_id:
            raise RuntimeError(
                f"Failed to get SharePoint list item ID for item {drive_item.id}"
            )
        securable = SharepointSecurable(
            kind=SharepointSecurableKind.LIST_ITEM, list_id=list_id, item_id=item_id
        )
    elif site_page:
        securable = SharepointSecurable(
            kind=SharepointSecurableKind.PAGE, page_url=site_page.get("webUrl")
        )
    else:
        raise RuntimeError("No drive item or site page provided")

    return _get_external_access_from_securable(
        reader,
        site_url,
        securable,
        permission_cache,
    )


def get_securable_external_access_from_sharepoint(
    reader: SharepointPermissionReader,
    site_url: str,
    securable: SharepointSecurable,
    permission_cache: SharepointPermissionCache | None = None,
) -> ExternalAccess:
    """The access that the role assignments of ``securable`` give. For a file
    with no role assignments of its own, the securable it inherits them from
    gives the same access as a read of the file."""
    return _get_external_access_from_securable(
        reader,
        site_url,
        securable,
        permission_cache or SharepointPermissionCache(),
    )


def get_hierarchy_node_external_access_from_sharepoint(
    reader: SharepointPermissionReader,
    site_url: str,
    node_type: HierarchyNodeType,
    list_id: str | None,
    folder_server_relative_path: str | None,
    permission_cache: SharepointPermissionCache | None = None,
) -> ExternalAccess:
    """``folder_server_relative_path`` is decoded, e.g. "/sites/eng/RD Docs/API"."""
    permission_cache = permission_cache or SharepointPermissionCache()
    if node_type == HierarchyNodeType.SITE:
        securable = SharepointSecurable(kind=SharepointSecurableKind.SITE)
    elif node_type == HierarchyNodeType.DRIVE and list_id:
        securable = SharepointSecurable(
            kind=SharepointSecurableKind.LIBRARY, list_id=list_id
        )
    elif node_type == HierarchyNodeType.FOLDER and folder_server_relative_path:
        securable = SharepointSecurable(
            kind=SharepointSecurableKind.FOLDER,
            folder_unique_id=reader.get_folder_unique_id(
                site_url=site_url,
                server_relative_path=folder_server_relative_path,
            ),
        )
    else:
        raise ValueError(f"Unsupported SharePoint hierarchy node: {node_type}")

    return _get_external_access_from_securable(
        reader,
        site_url,
        securable,
        permission_cache,
    )


def get_sharepoint_external_groups(
    reader: SharepointPermissionReader,
    site_url: str,
    expansions: EntraGroupExpansions | None = None,
) -> list[ExternalUserGroup]:
    """The groups that the site's role assignments name, with their members.
    Groups that only a file or folder names are expanded by the caller. A
    caller that reads many sites passes the ``expansions`` of its run."""
    assignments = reader.list_role_assignments(
        site_url=site_url,
        securable=SharepointSecurable(kind=SharepointSecurableKind.SITE),
    )
    groups = {
        group
        for member in granting_members(assignments)
        if member.principal_type in GROUP_PRINCIPAL_TYPES
        and (group := _assigned_group(reader, site_url, member)) is not None
    }
    groups_and_members: GroupsResult = _get_groups_and_members_recursively(
        reader, site_url, groups, is_group_sync=True, expansions=expansions
    )
    return [
        ExternalUserGroup(id=group_name, user_emails=list(emails))
        for group_name, emails in groups_and_members.groups_to_emails.items()
    ]


def get_entra_external_groups(
    reader: SharepointPermissionReader,
    group_ids: set[str],
    expansions: EntraGroupExpansions | None = None,
) -> list[ExternalUserGroup]:
    """The given Entra groups and each group inside them, with their member
    emails. A group that Entra no longer has yields nothing."""
    groups = {
        SharepointGroup(
            login_name=group_id,
            principal_type=SharepointPrincipalType.ENTRA_GROUP,
            name=group_id,
        )
        for group_id in group_ids
    }
    # Entra groups never read the site, so no site URL is needed.
    groups_and_members = _get_groups_and_members_recursively(
        reader, "", groups, is_group_sync=True, expansions=expansions
    )
    return [
        ExternalUserGroup(id=group_id, user_emails=list(emails))
        for group_id, emails in groups_and_members.groups_to_emails.items()
    ]
