from typing import Any
from unittest.mock import MagicMock

import pytest

from ee.onyx.external_permissions.zendesk.capability_checks import (
    build_zendesk_doc_permission_sync_checks,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.capability_checks.form_state import validate_form_state
from onyx.connectors.capability_checks.models import (
    CapabilityCheck,
    CapabilityCheckContext,
    CheckOutput,
)
from onyx.connectors.exceptions import InsufficientPermissionsError
from onyx.connectors.zendesk.config import ZendeskConnectorConfig
from onyx.connectors.zendesk.models import (
    ZendeskMembership,
    ZendeskTicketPage,
    ZendeskUser,
)
from onyx.connectors.zendesk.source_operations import ZendeskSourceOperations


def _run_ticket_check(page: ZendeskTicketPage) -> tuple[CheckOutput | None, Any]:
    gateway = MagicMock(spec=ZendeskSourceOperations)
    gateway.get_ticket_page.return_value = page
    gateway.list_ticket_comments.return_value = []
    context = CapabilityCheckContext(
        source=DocumentSource.ZENDESK,
        credential_json={},
        connector_specific_config={"content_type": "tickets"},
        source_operations=gateway,
    )
    check = next(
        c
        for c in build_zendesk_doc_permission_sync_checks()
        if c.check_id == "zendesk_ticket_access"
    )
    return check.run(context), gateway


def test_ticket_check_reads_comments_of_a_live_ticket() -> None:
    page = ZendeskTicketPage(
        data=[{"id": 1, "status": "deleted"}, {"id": 2, "status": "open"}],
        meta={"end_time": 1},
        has_more=False,
        users=[ZendeskUser(id=5, email="a@example.com")],
    )
    output, gateway = _run_ticket_check(page)
    assert output is None
    gateway.list_ticket_comments.assert_called_once_with(ticket_id=2)


def test_ticket_check_only_warns_without_user_emails() -> None:
    """Shared tickets from another Zendesk name users without emails."""
    page = ZendeskTicketPage(
        data=[{"id": 2, "status": "open"}],
        meta={"end_time": 1},
        has_more=False,
        users=[ZendeskUser(id=5)],
    )
    output, _ = _run_ticket_check(page)
    assert output is not None
    assert output.advisories


def _brand_check() -> CapabilityCheck[Any]:
    return next(
        c
        for c in build_zendesk_doc_permission_sync_checks()
        if c.check_id == "zendesk_brand_memberships"
    )


def _run_brand_check(
    brand_ids: list[int], pages: list[list[ZendeskMembership]]
) -> None:
    gateway = MagicMock(spec=ZendeskSourceOperations)
    gateway.list_brand_ids.return_value = brand_ids
    gateway.iterate_brand_memberships.return_value = iter(pages)
    context = CapabilityCheckContext(
        source=DocumentSource.ZENDESK,
        credential_json={},
        connector_specific_config={"content_type": "tickets"},
        source_operations=gateway,
    )
    _brand_check().run(context)


def test_brand_check_needs_memberships_only_with_several_brands() -> None:
    _run_brand_check([1], [])
    _run_brand_check([1, 2], [[ZendeskMembership(user_id=5, container_id=1)]])
    with pytest.raises(InsufficientPermissionsError, match="more than one brand"):
        _run_brand_check([1, 2], [])


@pytest.mark.parametrize(
    "content_type, applies", [("tickets", True), ("articles", False)]
)
def test_brand_check_applies_to_tickets(content_type: str, applies: bool) -> None:
    form_state = validate_form_state(
        ZendeskConnectorConfig, {"content_type": content_type}
    )
    assert _brand_check().applies(form_state) is applies
