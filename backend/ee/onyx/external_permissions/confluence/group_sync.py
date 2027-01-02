from collections.abc import Generator

from ee.onyx.db.external_perm import ExternalUserGroup
from ee.onyx.external_permissions.confluence.constants import ALL_CONF_EMAILS_GROUP_NAME
from ee.onyx.external_permissions.models import SyncEntityFailure
from ee.onyx.external_permissions.utils import MAX_FAILED_ENTITY_FRACTION
from onyx.configs.app_configs import CONFLUENCE_USE_ONYX_USERS_FOR_GROUP_SYNC
from onyx.connectors.confluence.source_operations import (
    ConfluenceSourceOperations,
    build_probed_confluence_gateway,
    user_list_variant,
)
from onyx.connectors.credentials_provider import OnyxDBCredentialsProvider
from onyx.db.background_error import emit_background_error
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.enums import SyncEntityKind
from onyx.db.models import ConnectorCredentialPair
from onyx.db.users import get_all_user_emails
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _build_group_member_email_map(
    source_operations: ConfluenceSourceOperations,
    cc_pair_id: int,
    failures: list[SyncEntityFailure],
    cap_failures: bool = True,
) -> dict[str, set[str]]:
    """A user whose groups cannot be read is left out of every group and added
    to ``failures``, which the caller owns so a later raise keeps them. The cap
    is off while the Onyx-users fallback runs, since it reads users this
    listing could not."""
    group_member_emails: dict[str, set[str]] = {}
    failed_before = len(failures)
    listed_user_count: int = 0
    users_without_email = 0
    users_without_groups = 0
    for user in source_operations.list_users(
        variant=user_list_variant(source_operations)
    ):
        listed_user_count += 1
        logger.info("Processing groups for user: %s", user)

        email = user.email
        if not email:
            # This field is only present in Confluence Server
            user_name = user.username
            if user_name:
                email = source_operations.get_listed_user_email(username=user_name)
                # The lookup logs and swallows its errors, so an outage of the
                # profile endpoint would otherwise skip every user unreported.
                if not email and user.type != "app":
                    failures.append(
                        SyncEntityFailure(
                            kind=SyncEntityKind.USER,
                            id=user.user_id,
                            name=user_name,
                            message="Could not read the user's email from Confluence",
                        )
                    )
                    continue
            else:
                logger.error("user result missing username field: %s", user)

        if not email:
            # If we still don't have an email, skip this user
            msg = f"user result missing email field: {user}"
            if user.type == "app":
                logger.warning(msg)
            else:
                users_without_email += 1
                logger.error(msg)
            continue

        try:
            # group name uniqueness is enforced by Confluence, so we can use it as a group ID
            all_users_groups: set[str] = {
                group["name"]
                for group in source_operations.list_user_groups(user_id=user.user_id)
            }
        except Exception as e:
            logger.exception("Error getting groups for user with email %s", email)
            failures.append(
                SyncEntityFailure(
                    kind=SyncEntityKind.USER,
                    id=user.user_id,
                    name=email,
                    message=str(e),
                )
            )
            continue
        for group_id in all_users_groups:
            group_member_emails.setdefault(group_id, set()).add(email)

        if not all_users_groups:
            users_without_groups += 1
            logger.error("No groups found for user with email: %s", email)
        else:
            logger.debug(
                "Found groups %s for user with email %s", all_users_groups, email
            )

    if users_without_email or users_without_groups:
        # One row for each sync: these users are often the same at each sync.
        emit_background_error(
            f"Confluence group sync listed {listed_user_count} users: "
            f"{users_without_email} without an email, "
            f"{users_without_groups} without a group. The log names them.",
            cc_pair_id=cc_pair_id,
        )

    failed_users = len(failures) - failed_before
    if cap_failures and failed_users > MAX_FAILED_ENTITY_FRACTION * listed_user_count:
        raise RuntimeError("Too many failed user group fetches during group sync")

    if not group_member_emails:
        msg = "No groups found for any users."
        emit_background_error(msg, cc_pair_id=cc_pair_id)
        logger.error(msg)

    return group_member_emails


def _build_group_member_email_map_from_onyx_users(
    source_operations: ConfluenceSourceOperations,
    failures: list[SyncEntityFailure],
) -> dict[str, set[str]]:
    """Hacky, but it's the only way to do this as long as the
    Confluence APIs are broken.

    This is fixed in Confluence Data Center 10.1.0, so first choice
    is to tell users to upgrade to 10.1.0.
    https://jira.atlassian.com/browse/CONFSERVER-95999
    """
    with get_session_with_current_tenant() as db_session:
        # don't include external since they are handled by the "through confluence"
        # user fetching mechanism
        user_emails = get_all_user_emails(db_session, include_external=False)

    def _infer_username_from_email(email: str) -> str:
        return email.split("@")[0]

    group_member_emails: dict[str, set[str]] = {}
    for email in user_emails:
        logger.info("Processing groups for user with email: %s", email)
        try:
            user_name = _infer_username_from_email(email)
            response = source_operations.get_user_by_username(username=user_name)
            user_key = response.get("userKey")
            if not user_key:
                logger.error("User key not found for user with email %s", email)
                continue

            # group name uniqueness is enforced by Confluence, so we can use it as a group ID
            all_users_groups: set[str] = {
                group["name"]
                for group in source_operations.list_user_groups(user_id=user_key)
            }
        except Exception as e:
            logger.exception("Error getting user details for user with email %s", email)
            failures.append(
                SyncEntityFailure(kind=SyncEntityKind.USER, id=email, message=str(e))
            )
            continue

        for group_id in all_users_groups:
            group_member_emails.setdefault(group_id, set()).add(email)
        if not all_users_groups:
            logger.error("No groups found for user with email: %s", email)
        else:
            logger.info(
                "Found groups %s for user with email %s", all_users_groups, email
            )

    return group_member_emails


def _build_final_group_to_member_email_map(
    source_operations: ConfluenceSourceOperations,
    cc_pair_id: int,
    failures: list[SyncEntityFailure],
    # if set, will infer confluence usernames from onyx users in addition to using the
    # confluence users API. This is a hacky workaround for the fact that the Confluence
    # users API is broken before Confluence Data Center 10.1.0.
    use_onyx_users: bool = CONFLUENCE_USE_ONYX_USERS_FOR_GROUP_SYNC,
) -> dict[str, set[str]]:
    group_to_member_email_map = _build_group_member_email_map(
        source_operations=source_operations,
        cc_pair_id=cc_pair_id,
        failures=failures,
        cap_failures=not use_onyx_users,
    )
    group_to_member_email_map_from_onyx_users: dict[str, set[str]] = {}
    if use_onyx_users:
        group_to_member_email_map_from_onyx_users = (
            _build_group_member_email_map_from_onyx_users(
                source_operations=source_operations,
                failures=failures,
            )
        )

    all_group_ids = set(group_to_member_email_map.keys()) | set(
        group_to_member_email_map_from_onyx_users.keys()
    )
    final_group_to_member_email_map = {}
    for group_id in all_group_ids:
        group_member_emails = group_to_member_email_map.get(
            group_id, set()
        ) | group_to_member_email_map_from_onyx_users.get(group_id, set())
        final_group_to_member_email_map[group_id] = group_member_emails

    return final_group_to_member_email_map


def confluence_group_sync(
    tenant_id: str,
    cc_pair: ConnectorCredentialPair,
) -> Generator[ExternalUserGroup | SyncEntityFailure, None, None]:
    provider = OnyxDBCredentialsProvider(
        tenant_id, cc_pair.connector.source, cc_pair.credential_id
    )
    source_operations = build_probed_confluence_gateway(
        credentials_provider=provider,
        connector_specific_config=cc_pair.connector.connector_specific_config,
    )

    failures: list[SyncEntityFailure] = []
    try:
        group_to_member_email_map = _build_final_group_to_member_email_map(
            source_operations, cc_pair.id, failures
        )
    except Exception:
        # The cap or a failed listing page still reports the users read so far.
        yield from failures
        raise
    yield from failures

    all_found_emails = set()
    for group_id, group_member_emails in group_to_member_email_map.items():
        yield (
            ExternalUserGroup(
                id=group_id,
                user_emails=list(group_member_emails),
            )
        )
        all_found_emails.update(group_member_emails)

    # Spaces with anonymous read grant this group on Cloud and Server/DC alike
    # (see space_access.py), so every user found here can read them.
    yield ExternalUserGroup(
        id=ALL_CONF_EMAILS_GROUP_NAME,
        user_emails=list(all_found_emails),
    )
