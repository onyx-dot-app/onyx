from typing import Annotated, Any

from pydantic import field_validator

from onyx.configs.app_configs import INDEX_BATCH_SIZE
from onyx.connectors.connector_config import ConnectorConfig, field_format_error
from onyx.connectors.field_policy import FieldClass, FieldPolicy
from onyx.connectors.planning_rule import ConnectorChangeOverride, RuleSteps

_INDEX_COLLABORATIVE_INBOXES = "index_collaborative_inboxes"
_COLLABORATIVE_INBOX_GROUPS = "collaborative_inbox_groups"


class GmailConnectorConfig(ConnectorConfig):
    batch_size: Annotated[int, FieldPolicy(FieldClass.COSMETIC)] = INDEX_BATCH_SIZE
    # Whether the mail that Collaborative Inbox groups deliver is indexed once
    # for the group, not once per member.
    index_collaborative_inboxes: Annotated[bool, FieldPolicy(FieldClass.BEHAVIOR)] = (
        True
    )
    # Addresses of the only groups to index that way. Empty: every Collaborative
    # Inbox group of the account.
    collaborative_inbox_groups: Annotated[
        list[str] | None, FieldPolicy(FieldClass.BEHAVIOR)
    ] = None

    # Normalized so that a reorder or a case change is not a config change.
    @field_validator("collaborative_inbox_groups", mode="before")
    @classmethod
    def _normalize_collaborative_inbox_groups(cls, value: Any) -> Any:
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return value
        return sorted({entry.strip().lower() for entry in value if entry.strip()})

    @field_validator("collaborative_inbox_groups")
    @classmethod
    def _collaborative_inbox_groups_are_addresses(
        cls, value: list[str] | None
    ) -> list[str] | None:
        if any(entry.count("@") != 1 for entry in value or []):
            raise field_format_error(
                "Enter each group as an email address, such as support@example.com."
            )
        return value


_NO_GROUP_MAIL_STEPS = ConnectorChangeOverride(
    rule_steps=RuleSteps(
        field_names=frozenset(
            {_INDEX_COLLABORATIVE_INBOXES, _COLLABORATIVE_INBOX_GROUPS}
        )
    )
)


def gmail_planning_rule(
    old: GmailConnectorConfig, new: GmailConnectorConfig
) -> ConnectorChangeOverride | None:
    # By design, more group mail applies to mail indexed from then on. Older
    # mail stays in its owner-only thread documents: a re-index reads every
    # mailbox, so the admin starts it. Less group mail keeps the full re-index.
    old_groups = _group_set_to_index(old)
    new_groups = _group_set_to_index(new)
    if new_groups is not None and (old_groups is None or old_groups - new_groups):
        return None
    return _NO_GROUP_MAIL_STEPS


def get_groups_to_index(
    index_collaborative_inboxes: bool, collaborative_inbox_groups: list[str] | None
) -> list[str] | None:
    """The groups whose mail is indexed once for the group. None: every
    Collaborative Inbox group of the account. Empty: none."""
    if not index_collaborative_inboxes:
        return []
    return collaborative_inbox_groups or None


def _group_set_to_index(config: GmailConnectorConfig) -> frozenset[str] | None:
    groups = get_groups_to_index(
        config.index_collaborative_inboxes, config.collaborative_inbox_groups
    )
    return None if groups is None else frozenset(groups)
