"""Mail that a Collaborative Inbox group delivers is one document for the
group, built the same from every member's copy, and never from the copy of a
mailbox outside the group."""

import json
from base64 import urlsafe_b64encode
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import httplib2
import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as ServiceAccountCredentials
from googleapiclient.errors import HttpError

from onyx.access.models import ExternalAccess
from onyx.access.utils import build_ext_group_names_for_storage
from onyx.cache.interface import CacheLockLostError
from onyx.configs.constants import DocumentSource
from onyx.connectors.exceptions import (
    ConnectorValidationError,
    InsufficientPermissionsError,
)
from onyx.connectors.gmail import collaborative_inbox
from onyx.connectors.gmail import connector as gmail_connector_module
from onyx.connectors.gmail.collaborative_inbox import (
    CollaborativeInboxLookup,
    build_groups_settings_service,
    discover_collaborative_inbox_groups,
    get_delivering_groups,
    get_group_members,
    get_rfc_message_id,
    has_member_with_each_email_delivery,
    is_collaborative_inbox,
)
from onyx.connectors.gmail.config import GmailConnectorConfig
from onyx.connectors.gmail.connector import (
    GmailConnector,
    thread_to_document,
    thread_to_documents,
)
from onyx.connectors.gmail.models import DiscoveredGroups, GroupMembers, GroupRole
from onyx.connectors.google_utils.resources import GoogleService
from onyx.connectors.google_utils.shared_constants import MISSING_SCOPES_ERROR_STR
from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    SlimDocument,
)
from onyx.db.models import Document as DBDocument
from onyx.indexing.indexing_pipeline import get_docs_to_update
from onyx.key_value_store.interface import KvKeyNotFoundError

_GROUP = "support@example.com"
_OTHER_GROUP = "legal@example.com"
_MEMBER = "member@example.com"
_OTHER_MEMBER = "other-member@example.com"
_OUTSIDER = "outsider@example.com"
_GROUP_ACCESS = ExternalAccess(
    external_user_emails=set(), external_user_group_ids={_GROUP}, is_public=False
)


def _message(
    gmail_id: str,
    rfc_message_id: str | None = "abc@mail.example.com",
    group: str | None = _GROUP,
    body: str = "Hello team",
) -> dict[str, Any]:
    headers = [
        {"name": "From", "value": "Reader <reader@customer.com>"},
        {"name": "To", "value": group or _MEMBER},
        {"name": "Subject", "value": "Billing question"},
        {"name": "Date", "value": "Sat, 2 Nov 2024 10:32:57 -0700"},
    ]
    if rfc_message_id is not None:
        headers.append({"name": "Message-ID", "value": f"<{rfc_message_id}>"})
    if group is not None:
        headers.append({"name": "List-ID", "value": f"<{group.replace('@', '.')}>"})
        headers.append({"name": "X-BeenThere", "value": group})
    return {
        "id": gmail_id,
        "payload": {
            "mimeType": "text/plain",
            "headers": headers,
            "body": {"data": urlsafe_b64encode(body.encode()).decode()},
        },
    }


@pytest.fixture(autouse=True)
def discovery_lock() -> Iterator[MagicMock]:
    """The discovery lock, free unless a test says another run holds it."""
    lock = MagicMock()
    lock.acquire.return_value = True
    with patch.object(collaborative_inbox, "get_cache_backend") as get_cache_backend:
        get_cache_backend.return_value.lock.return_value = lock
        yield lock


@pytest.fixture
def group_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[MagicMock]:
    """Google answers that the credential has settings access, that every
    address is a Collaborative Inbox, and that it has two members. Runs as EE,
    so group access resolves."""
    monkeypatch.setattr(
        "onyx.connectors.gmail.access.global_version.is_ee_version", lambda: True
    )
    api = MagicMock()
    api.is_collaborative_inbox.return_value = True
    api.get_group_members.return_value = GroupMembers(
        user_emails=frozenset({_MEMBER, _OTHER_MEMBER}), has_all_account_users=False
    )
    with (
        patch.object(
            collaborative_inbox,
            "build_groups_settings_service",
            api.build_groups_settings_service,
        ),
        patch.object(
            collaborative_inbox, "is_collaborative_inbox", api.is_collaborative_inbox
        ),
        patch.object(collaborative_inbox, "get_group_members", api.get_group_members),
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            return_value=True,
        ),
        patch.object(collaborative_inbox, "get_google_service"),
    ):
        yield api


def _lookup(group_emails: list[str] | None = None) -> CollaborativeInboxLookup:
    return CollaborativeInboxLookup(
        MagicMock(),
        "admin@example.com",
        [_GROUP] if group_emails is None else group_emails,
    )


def _http_error(status: int) -> HttpError:
    return HttpError(
        resp=httplib2.Response({"status": status}),
        content=json.dumps({"error": {"code": status, "message": "error"}}).encode(),
    )


def test_delivering_groups_are_the_listed_groups_in_x_beenthere() -> None:
    groups = frozenset({_GROUP})

    assert get_delivering_groups(_message("m1"), groups) == [_GROUP]
    assert get_delivering_groups(_message("m1", group=None), groups) == []
    assert get_delivering_groups(_message("m1", group=_OTHER_GROUP), groups) == []

    no_been_there = _message("m1")
    no_been_there["payload"]["headers"].pop()
    assert get_delivering_groups(no_been_there, groups) == []


def test_delivering_groups_read_the_address_before_a_header_parameter() -> None:
    """Google Groups sends `X-BeenThere: group@example.com; h="..."`."""
    message = _message("m1")
    message["payload"]["headers"][-1]["value"] = (
        'Support@example.com; h="ATskLdeGXp4vGnh3CQhAnDoQxPXAbRi3Sd4roGt/N8j+QPc5Zg=="'
    )

    assert get_delivering_groups(message, frozenset({_GROUP})) == [_GROUP]


def _nested_delivery_message() -> dict[str, Any]:
    """A copy that the nested group delivered for its parent, as Google sends
    it: one X-BeenThere for each group, and the List-ID of the nested group."""
    message = _message("m1", group=_OTHER_GROUP)
    message["payload"]["headers"].append(
        {"name": "X-BeenThere", "value": f'{_GROUP}; h="ATskLdfe5OyXXJXOLMGBQ=="'}
    )
    return message


def test_delivering_groups_name_a_group_once() -> None:
    message = _message("m1")
    message["payload"]["headers"].append({"name": "X-BeenThere", "value": _GROUP})

    assert get_delivering_groups(message, frozenset({_GROUP})) == [_GROUP]


def test_lookup_keeps_only_the_delivering_groups_of_the_mailbox(
    group_api: MagicMock,
) -> None:
    """A mailbox can belong to only one of the groups that a copy names."""
    group_api.get_group_members.side_effect = lambda _, group_email, **__: GroupMembers(
        user_emails=frozenset({_MEMBER} if group_email == _GROUP else set()),
        has_all_account_users=False,
    )

    groups = _lookup([_GROUP, _OTHER_GROUP]).get_groups(
        _nested_delivery_message(), _MEMBER
    )

    assert groups == [_GROUP]


def test_delivering_groups_include_the_parent_of_a_nested_group() -> None:
    message = _nested_delivery_message()

    assert get_delivering_groups(message, frozenset({_GROUP})) == [_GROUP]
    assert get_delivering_groups(message, frozenset({_GROUP, _OTHER_GROUP})) == [
        _OTHER_GROUP,
        _GROUP,
    ]


def test_a_copy_from_a_nested_group_is_a_document_of_each_group(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    thread = {"id": "18f0aaaa", "messages": [_nested_delivery_message()]}

    documents = thread_to_documents(thread, _MEMBER, _lookup([_GROUP, _OTHER_GROUP]))

    assert [document.id for document in documents] == [
        f"{_OTHER_GROUP}:abc@mail.example.com",
        f"{_GROUP}:abc@mail.example.com",
    ]


def test_lookup_returns_the_group_only_for_a_member_mailbox(
    group_api: MagicMock,
) -> None:
    lookup = _lookup()

    assert lookup.get_groups(_message("m1"), _MEMBER) == [_GROUP]
    assert lookup.get_groups(_message("m2"), "Member@Example.com") == [_GROUP]
    assert lookup.get_groups(_message("m3"), _OUTSIDER) == []
    # One settings read and one member listing serve the whole run.
    assert group_api.is_collaborative_inbox.call_count == 1
    assert group_api.get_group_members.call_count == 1


def test_lookup_matches_a_group_address_in_any_letter_case(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    lookup = _lookup(["Support@Example.com"])

    assert lookup.get_groups(_message("m1"), _MEMBER) == [_GROUP]


def test_lookup_counts_every_mailbox_when_the_group_holds_the_whole_account(
    group_api: MagicMock,
) -> None:
    group_api.get_group_members.return_value = GroupMembers(
        user_emails=frozenset(), has_all_account_users=True
    )
    lookup = _lookup()

    assert lookup.get_groups(_message("m1"), _OUTSIDER) == [_GROUP]
    assert lookup.get_groups_of_member(_OUTSIDER) == [_GROUP]


def test_group_members_keeps_users_and_marks_the_whole_account_member() -> None:
    admin_service = MagicMock()
    list_members = admin_service.members.return_value.list
    list_members.return_value.execute.return_value = {
        "members": [
            {"email": "Owner@example.com", "role": "OWNER", "type": "USER"},
            {"email": _MEMBER, "role": "MEMBER", "type": "USER"},
            {"email": "nested@example.com", "role": "MEMBER", "type": "GROUP"},
            {"role": "MEMBER", "type": "CUSTOMER"},
        ]
    }

    members = get_group_members(admin_service, _GROUP, include_nested_groups=True)

    assert members == GroupMembers(
        user_emails=frozenset({"owner@example.com", _MEMBER}),
        has_all_account_users=True,
    )
    assert list_members.call_args.kwargs["includeDerivedMembership"] is True
    assert "roles" not in list_members.call_args.kwargs

    owners = get_group_members(
        admin_service,
        _GROUP,
        include_nested_groups=False,
        roles=frozenset({GroupRole.OWNER}),
    )

    # Filtered here as well as by Google.
    assert owners == GroupMembers(
        user_emails=frozenset({"owner@example.com"}), has_all_account_users=False
    )
    assert list_members.call_args.kwargs["roles"] == "OWNER"


def test_group_members_fails_past_the_member_limit_and_checks_the_deadline() -> None:
    admin_service = MagicMock()
    admin_service.members.return_value.list.return_value.execute.return_value = {
        "members": [
            {"email": _MEMBER, "role": "MEMBER", "type": "USER"},
            {"email": _OTHER_MEMBER, "role": "MEMBER", "type": "USER"},
        ]
    }
    check_deadline = MagicMock()

    get_group_members(
        admin_service,
        _GROUP,
        include_nested_groups=True,
        check_deadline=check_deadline,
    )
    assert check_deadline.call_count == 2

    with (
        patch.object(collaborative_inbox, "_MAX_GROUP_MEMBERS", 1),
        pytest.raises(RuntimeError, match="more than 1 members"),
    ):
        get_group_members(admin_service, _GROUP, include_nested_groups=True)


def test_lookup_ignores_a_group_without_collaborative_inbox(
    group_api: MagicMock,
) -> None:
    group_api.is_collaborative_inbox.return_value = False
    lookup = _lookup()

    assert lookup.get_groups(_message("m1"), _MEMBER) == []
    assert lookup.get_groups_without_collaborative_inbox() == [_GROUP]
    group_api.get_group_members.assert_not_called()


def test_lookup_makes_no_google_call_when_it_indexes_no_group(
    group_api: MagicMock,
) -> None:
    lookup = _lookup(group_emails=[])

    assert lookup.get_groups(_message("m1"), _MEMBER) == []
    assert lookup.get_groups_of_member(_MEMBER) == []
    group_api.build_groups_settings_service.assert_not_called()


def test_settings_service_is_unavailable_without_the_delegated_scope() -> None:
    creds = MagicMock(spec=ServiceAccountCredentials)
    creds.with_scopes.return_value = MagicMock(spec=ServiceAccountCredentials)
    scoped_creds = creds.with_scopes.return_value.with_subject.return_value

    scoped_creds.refresh.side_effect = RefreshError(
        f"unauthorized_client: {MISSING_SCOPES_ERROR_STR}"
    )
    assert build_groups_settings_service(creds, "admin@example.com") is None

    # Any other token failure must not read as "scope missing": the slim
    # listing would then list no group mail and pruning would delete it.
    scoped_creds.refresh.side_effect = RefreshError("invalid_grant")
    with pytest.raises(RefreshError):
        build_groups_settings_service(creds, "admin@example.com")

    # Onyx's OAuth consent does not request this scope.
    assert build_groups_settings_service(MagicMock(), "admin@example.com") is None


def test_collaborative_inbox_flag_reads_the_string_boolean() -> None:
    settings_service = MagicMock()
    execute = settings_service.groups.return_value.get.return_value.execute

    execute.return_value = {"enableCollaborativeInbox": "true"}
    assert is_collaborative_inbox(settings_service, _GROUP) is True
    execute.return_value = {"enableCollaborativeInbox": "false"}
    assert is_collaborative_inbox(settings_service, _GROUP) is False
    execute.side_effect = _http_error(404)
    assert is_collaborative_inbox(settings_service, _GROUP) is False
    # A denied read is not "no": the slim listing would list no group mail and
    # pruning would delete it.
    execute.side_effect = _http_error(403)
    with pytest.raises(HttpError):
        is_collaborative_inbox(settings_service, _GROUP)


def test_thread_splits_into_group_documents_and_a_personal_document(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    thread = {
        "id": "18f0aaaa",
        "messages": [
            _message("m1", "first@mail.example.com", body="Customer asks"),
            _message("m2", "private@mail.example.com", group=None, body="Off list"),
            _message("m3", "second@mail.example.com", body="Agent answers"),
        ],
    }

    documents = thread_to_documents(thread, _MEMBER, _lookup())

    assert [document.id for document in documents] == [
        f"{_GROUP}:first@mail.example.com",
        f"{_GROUP}:second@mail.example.com",
        "18f0aaaa",
    ]
    first, second, personal = documents
    assert first.external_access == _GROUP_ACCESS
    assert second.external_access == _GROUP_ACCESS
    assert first.semantic_identifier == "Billing question"
    assert [section.link for section in first.sections] == [
        "https://mail.google.com/mail/u/0/#search/"
        "rfc822msgid%3Afirst%40mail.example.com"
    ]
    assert "Customer asks" in (first.sections[0].text or "")
    # The off-list reply stays with the mailbox owner, and alone.
    assert personal.external_access == ExternalAccess(
        external_user_emails={_MEMBER}, external_user_group_ids=set(), is_public=False
    )
    assert [section.text for section in personal.sections] == [
        section.text
        for section in _thread_document(
            {"id": "18f0aaaa", "messages": [thread["messages"][1]]}, _MEMBER
        ).sections
    ]


def _thread_document(thread: dict[str, Any], user_email: str) -> Document:
    document = thread_to_document(thread, user_email)
    assert document is not None
    return document


def test_every_member_copy_builds_the_same_group_document(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """Gmail message and thread ids differ per mailbox. The indexing pipeline
    skips a later copy only if its id, content hash, access and timestamp
    match the stored document."""
    lookup = _lookup()
    (from_member,) = thread_to_documents(
        {"id": "18f0aaaa", "messages": [_message("m-member")]}, _MEMBER, lookup
    )
    (from_other_member,) = thread_to_documents(
        {"id": "18f0bbbb", "messages": [_message("m-other")]}, _OTHER_MEMBER, lookup
    )

    assert from_member.id == from_other_member.id
    assert from_member.content_hash() == from_other_member.content_hash()
    assert from_member.sections == from_other_member.sections
    assert from_member.external_access == from_other_member.external_access
    assert from_member.doc_updated_at == from_other_member.doc_updated_at


def test_indexing_skips_a_second_member_copy_as_unchanged(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """The group document is embedded once, however many members hold a copy."""
    lookup = _lookup()
    (stored,) = thread_to_documents(
        {"id": "18f0aaaa", "messages": [_message("m-member")]}, _MEMBER, lookup
    )
    (later_copy,) = thread_to_documents(
        {"id": "18f0bbbb", "messages": [_message("m-other")]}, _OTHER_MEMBER, lookup
    )
    db_document = DBDocument(
        id=stored.id,
        semantic_id=stored.semantic_identifier,
        doc_updated_at=stored.doc_updated_at,
        content_hash=stored.content_hash(),
        external_user_emails=[],
        external_user_group_ids=list(
            build_ext_group_names_for_storage({_GROUP}, DocumentSource.GMAIL)
        ),
        is_public=False,
    )

    # Docprocessing runs with the timestamp gate off, so the hash gate decides.
    to_update = get_docs_to_update(
        [later_copy], [db_document], ignore_timestamp_gate=True
    )

    assert to_update.updatable_docs == []


def test_a_message_sent_to_two_groups_is_one_document_per_group(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    lookup = _lookup(group_emails=[_GROUP, _OTHER_GROUP])
    thread = {
        "id": "18f0aaaa",
        "messages": [_message("m1"), _message("m2", group=_OTHER_GROUP)],
    }

    documents = thread_to_documents(thread, _MEMBER, lookup)

    assert [document.id for document in documents] == [
        f"{_GROUP}:abc@mail.example.com",
        f"{_OTHER_GROUP}:abc@mail.example.com",
    ]
    assert [document.external_access for document in documents] == [
        _GROUP_ACCESS,
        ExternalAccess(
            external_user_emails=set(),
            external_user_group_ids={_OTHER_GROUP},
            is_public=False,
        ),
    ]


@pytest.mark.parametrize(
    ("user_email", "message"),
    [
        (_OUTSIDER, _message("m1")),
        (_MEMBER, _message("m1", rfc_message_id=None)),
    ],
    ids=["mailbox outside the group", "no Message-ID header"],
)
def test_group_mail_stays_a_thread_document_when_a_check_fails(
    group_api: MagicMock,  # noqa: ARG001
    user_email: str,
    message: dict[str, Any],
) -> None:
    thread = {"id": "18f0aaaa", "messages": [message]}

    documents = thread_to_documents(thread, user_email, _lookup())

    assert documents == [_thread_document(thread, user_email)]


def _group_mail_connector(group_emails: list[str] | None = None) -> GmailConnector:
    connector = GmailConnector(collaborative_inbox_groups=group_emails or [_GROUP])
    connector._creds = MagicMock()
    connector._primary_admin_email = "admin@example.com"
    return connector


class _FakeGmailBatch:
    def __init__(self, gmail: "_FakeGmail", callback: Any) -> None:
        self._gmail = gmail
        self._callback = callback
        self._thread_ids: list[str] = []

    def add(self, request: str, request_id: str) -> None:  # noqa: ARG002
        self._thread_ids.append(request)

    def execute(self) -> None:
        for thread_id in self._thread_ids:
            outcome = self._gmail.threads_by_id[thread_id]
            if isinstance(outcome, HttpError):
                self._callback(thread_id, None, outcome)
            else:
                self._callback(thread_id, outcome, None)


class _FakeGmail:
    """One mailbox. A `list:` search returns ``group_thread_ids`` or fails with
    ``group_search_error``, an `rfc822msgid:` search returns the threads that
    hold that message, and any other thread listing returns every thread."""

    def __init__(
        self,
        threads_by_id: dict[str, dict[str, Any] | HttpError],
        group_thread_ids: list[str],
        group_search_error: HttpError | None = None,
    ) -> None:
        self.threads_by_id = threads_by_id
        self.group_thread_ids = group_thread_ids
        self.group_search_error = group_search_error
        self.list_kwargs: list[dict[str, Any]] = []
        self.get_kwargs: list[dict[str, Any]] = []

    def users(self) -> "_FakeGmail":
        return self

    def threads(self) -> "_FakeGmail":
        return self

    def list(self, **kwargs: Any) -> MagicMock:  # noqa: A003
        self.list_kwargs.append(kwargs)
        query: str = kwargs.get("q") or ""
        request = MagicMock()
        if query.startswith("rfc822msgid:"):
            thread_ids = [
                thread_id
                for thread_id, thread in self.threads_by_id.items()
                if not isinstance(thread, HttpError)
                and any(
                    get_rfc_message_id(message) == query.removeprefix("rfc822msgid:")
                    for message in thread["messages"]
                )
            ]
        elif "list:" in query:
            if self.group_search_error is not None:
                request.execute.side_effect = self.group_search_error
            thread_ids = self.group_thread_ids
        else:
            thread_ids = list(self.threads_by_id)
        request.execute.return_value = {"threads": [{"id": i} for i in thread_ids]}
        return request

    def get(self, id: str, **kwargs: Any) -> str:  # noqa: A002
        self.get_kwargs.append(kwargs)
        return id

    def new_batch_http_request(self, callback: Any) -> _FakeGmailBatch:
        return _FakeGmailBatch(self, callback)


def _list_slim_documents(
    connector: GmailConnector,
    gmail: _FakeGmail,
    user_email: str = _MEMBER,
    start: float | None = None,
) -> list[SlimDocument]:
    def fake_get_google_service(service: GoogleService, _: object, __: str) -> object:
        assert service is GoogleService.GMAIL
        return gmail

    with (
        patch.object(GmailConnector, "_get_all_user_emails", return_value=[user_email]),
        patch.object(
            gmail_connector_module,
            "get_google_service",
            side_effect=fake_get_google_service,
        ),
        patch.object(gmail_connector_module.time, "sleep"),
    ):
        return [
            item
            for batch in connector.retrieve_all_slim_docs_perm_sync(start=start)
            for item in batch
            if isinstance(item, SlimDocument)
        ]


def _owner_access(user_email: str) -> ExternalAccess:
    return ExternalAccess(
        external_user_emails={user_email},
        external_user_group_ids=set(),
        is_public=False,
    )


def test_slim_listing_lists_group_documents_and_keeps_every_thread(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    gmail = _FakeGmail(
        threads_by_id={
            "18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]},
            "18f0bbbb": {"id": "18f0bbbb", "messages": [_message("m2", group=None)]},
            "18f0cccc": {
                "id": "18f0cccc",
                "messages": [
                    _message("m3", rfc_message_id="def@mail.example.com"),
                    _message("m4", group=None),
                ],
            },
        },
        group_thread_ids=["18f0aaaa", "18f0cccc"],
    )

    slim_documents = _list_slim_documents(_group_mail_connector(), gmail)

    # Pruning deletes a thread document that is not listed. A thread of only
    # group mail has no document, so it carries no access and the permission
    # sync skips it.
    assert [(slim.id, slim.external_access) for slim in slim_documents] == [
        ("18f0bbbb", _owner_access(_MEMBER)),
        (f"{_GROUP}:abc@mail.example.com", _GROUP_ACCESS),
        ("18f0aaaa", None),
        (f"{_GROUP}:def@mail.example.com", _GROUP_ACCESS),
        ("18f0cccc", _owner_access(_MEMBER)),
    ]
    assert (
        gmail.get_kwargs
        == [
            {
                "userId": _MEMBER,
                "fields": "id, messages(id, payload(headers))",
                "format": "metadata",
                "metadataHeaders": ["X-BeenThere", "Message-ID"],
            }
        ]
        * 2
    )


def test_slim_listing_keeps_access_for_a_thread_with_a_message_the_crawl_keeps(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """A group message with no Message-ID stays in the thread document, so the
    thread keeps its owner's access."""
    gmail = _FakeGmail(
        threads_by_id={
            "18f0aaaa": {
                "id": "18f0aaaa",
                "messages": [_message("m1"), _message("m2", rfc_message_id=None)],
            }
        },
        group_thread_ids=["18f0aaaa"],
    )

    slim_documents = _list_slim_documents(_group_mail_connector(), gmail)

    assert [(slim.id, slim.external_access) for slim in slim_documents] == [
        (f"{_GROUP}:abc@mail.example.com", _GROUP_ACCESS),
        ("18f0aaaa", _owner_access(_MEMBER)),
    ]


def test_slim_listing_lists_every_thread_once_across_group_mail_batches(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """Pruning deletes a document that the listing leaves out."""
    thread_ids = ["18f0aaaa", "18f0bbbb", "18f0cccc", "18f0dddd"]
    gmail = _FakeGmail(
        threads_by_id={
            thread_id: {
                "id": thread_id,
                "messages": [
                    _message("m1", rfc_message_id=f"{thread_id}@mail.example.com")
                ],
            }
            for thread_id in thread_ids
        },
        group_thread_ids=thread_ids[:3],
    )

    with patch.object(gmail_connector_module, "SLIM_BATCH_SIZE", 1):
        slim_documents = _list_slim_documents(_group_mail_connector(), gmail)

    assert sorted(slim.id for slim in slim_documents) == sorted(
        [
            *thread_ids,
            *(f"{_GROUP}:{thread_id}@mail.example.com" for thread_id in thread_ids[:3]),
        ]
    )


def test_slim_listing_finds_group_mail_older_than_the_listed_range(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """The crawl indexes every message of a thread that has one message in
    range. Gmail applies a date range and the Spam and Trash filter to each
    message, so the group search must not carry them: it would miss an old or
    trashed group message of a listed thread, and pruning would delete it."""
    gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]}},
        group_thread_ids=["18f0aaaa"],
    )

    slim_documents = _list_slim_documents(
        _group_mail_connector(), gmail, start=1_700_000_000
    )

    assert [slim.id for slim in slim_documents] == [
        f"{_GROUP}:abc@mail.example.com",
        "18f0aaaa",
    ]
    group_search, thread_listing = gmail.list_kwargs
    assert group_search["q"] == f"list:{_GROUP}"
    assert group_search["includeSpamTrash"] is True
    assert thread_listing["q"] == "after:1700000000"


def test_slim_listing_reads_only_the_group_threads_it_listed(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """A group thread outside the listed range is not read: an incremental
    permission sync must not fetch every group thread of every member."""
    gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]}},
        group_thread_ids=["18f0aaaa", "18f0cccc"],
    )

    slim_documents = _list_slim_documents(_group_mail_connector(), gmail)

    assert [slim.id for slim in slim_documents] == [
        f"{_GROUP}:abc@mail.example.com",
        "18f0aaaa",
    ]
    assert len(gmail.get_kwargs) == 1


def test_slim_listing_skips_the_group_search_for_a_mailbox_outside_the_group(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]}},
        group_thread_ids=["18f0aaaa"],
    )

    slim_documents = _list_slim_documents(
        _group_mail_connector(), gmail, user_email=_OUTSIDER
    )

    assert [slim.id for slim in slim_documents] == ["18f0aaaa"]
    assert [kwargs.get("q") for kwargs in gmail.list_kwargs] == [None]


@pytest.mark.parametrize("status", [400, 403, 404])
def test_slim_listing_fails_when_a_group_thread_cannot_be_read(
    group_api: MagicMock,  # noqa: ARG001
    status: int,
) -> None:
    """A group document that the listing leaves out is deleted by pruning. A
    denied read counts too: the batch read reports it as "not in this mailbox"."""
    gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": _http_error(status)}, group_thread_ids=["18f0aaaa"]
    )

    with pytest.raises(RuntimeError, match="while listing group mail"):
        _list_slim_documents(_group_mail_connector(), gmail)


def test_slim_listing_fails_when_only_the_group_search_is_denied(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """A mailbox that lists its threads can be read. Its group documents would
    go unlisted, and pruning would delete them."""
    gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]}},
        group_thread_ids=["18f0aaaa"],
        group_search_error=_http_error(403),
    )

    with pytest.raises(RuntimeError, match="denied the group mail search"):
        _list_slim_documents(_group_mail_connector(), gmail)


def test_slim_listing_skips_a_mailbox_it_cannot_read(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    gmail = _FakeGmail(
        threads_by_id={}, group_thread_ids=[], group_search_error=_http_error(404)
    )

    assert _list_slim_documents(_group_mail_connector(), gmail) == []


def test_slim_listing_fails_past_the_group_thread_limit(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    gmail = _FakeGmail(threads_by_id={}, group_thread_ids=["18f0aaaa", "18f0bbbb"])

    with (
        patch.object(gmail_connector_module, "_MAX_GROUP_THREADS_PER_MAILBOX", 1),
        pytest.raises(RuntimeError, match="more than 1 group mail threads"),
    ):
        _list_slim_documents(_group_mail_connector(), gmail)


def _reindex(
    connector: GmailConnector,
    gmail_by_mailbox: dict[str, _FakeGmail],
    document_id: str,
) -> list[Document | ConnectorFailure]:
    def fake_get_google_service(
        service: GoogleService, _: object, user_email: str
    ) -> object:
        assert service is GoogleService.GMAIL
        return gmail_by_mailbox[user_email]

    failure = ConnectorFailure(
        failed_document=DocumentFailure(document_id=document_id),
        failure_message="embedding failed",
    )
    with (
        patch.object(
            GmailConnector, "_get_all_user_emails", return_value=list(gmail_by_mailbox)
        ),
        patch.object(
            gmail_connector_module,
            "get_google_service",
            side_effect=fake_get_google_service,
        ),
        patch.object(gmail_connector_module.time, "sleep"),
    ):
        return [
            item
            for item in connector.reindex([failure])
            if isinstance(item, (Document, ConnectorFailure))
        ]


def test_reindex_finds_a_group_document_by_its_message_id(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    """A group document id holds no thread id, and thread ids differ per
    mailbox, so the retry searches a member's mailbox for the Message-ID."""
    thread = {"id": "18f0aaaa", "messages": [_message("m1"), _message("m2", "b@x")]}
    outsider_gmail = _FakeGmail(threads_by_id={"18f0cccc": thread}, group_thread_ids=[])
    member_gmail = _FakeGmail(threads_by_id={"18f0aaaa": thread}, group_thread_ids=[])

    results = _reindex(
        _group_mail_connector(),
        {_OUTSIDER: outsider_gmail, _MEMBER: member_gmail},
        f"{_GROUP}:abc@mail.example.com",
    )

    (document,) = results
    assert isinstance(document, Document)
    assert document.id == f"{_GROUP}:abc@mail.example.com"
    assert document.external_access == _GROUP_ACCESS
    # A mailbox outside the group is not searched.
    assert outsider_gmail.list_kwargs == []
    assert member_gmail.list_kwargs[0]["includeSpamTrash"] is True


@pytest.mark.parametrize(
    ("document_id", "message"),
    [
        (f"{_GROUP}:gone@mail.example.com", "holds the group message"),
        (f"{_OTHER_GROUP}:abc@mail.example.com", "neither a Gmail thread id nor"),
    ],
    ids=["no mailbox holds the message", "group not listed on the connector"],
)
def test_reindex_reports_a_group_document_it_cannot_find(
    group_api: MagicMock,  # noqa: ARG001
    document_id: str,
    message: str,
) -> None:
    member_gmail = _FakeGmail(
        threads_by_id={"18f0aaaa": {"id": "18f0aaaa", "messages": [_message("m1")]}},
        group_thread_ids=[],
    )

    (failure,) = _reindex(_group_mail_connector(), {_MEMBER: member_gmail}, document_id)

    assert isinstance(failure, ConnectorFailure)
    assert failure.failed_document is not None
    assert failure.failed_document.document_id == document_id
    assert message in failure.failure_message


def test_slim_listing_fails_when_a_group_stopped_qualifying(
    group_api: MagicMock,
) -> None:
    """Pruning does not validate the connector first. An empty group listing
    would delete every document of the group."""
    group_api.is_collaborative_inbox.return_value = False
    gmail = _FakeGmail(threads_by_id={}, group_thread_ids=[])

    with pytest.raises(ConnectorValidationError, match=_GROUP):
        _list_slim_documents(_group_mail_connector(), gmail)


def test_validation_names_every_group_without_collaborative_inbox(
    group_api: MagicMock,
) -> None:
    _group_mail_connector([_GROUP, _OTHER_GROUP]).validate_connector_settings()

    group_api.is_collaborative_inbox.return_value = False
    with pytest.raises(ConnectorValidationError, match=f"{_OTHER_GROUP}, {_GROUP}"):
        _group_mail_connector([_GROUP, _OTHER_GROUP]).validate_connector_settings()


def test_validation_fails_when_the_credential_lacks_the_settings_scope(
    group_api: MagicMock,
) -> None:
    group_api.build_groups_settings_service.return_value = None

    with pytest.raises(InsufficientPermissionsError, match="apps.groups.settings"):
        _group_mail_connector().validate_connector_settings()

    # Every group of the account needs the scope too.
    connector = GmailConnector()
    connector._creds = MagicMock(spec=ServiceAccountCredentials)
    connector._primary_admin_email = "admin@example.com"
    with pytest.raises(InsufficientPermissionsError, match="apps.groups.settings"):
        connector.validate_connector_settings()

    # An OAuth credential cannot get the scope, so it indexes no group mail.
    connector = GmailConnector()
    connector._creds = MagicMock(spec=OAuthCredentials)
    connector._primary_admin_email = "admin@example.com"
    connector.validate_connector_settings()
    assert connector.inbox_lookup.group_emails == frozenset()

    # No group mail, nothing to check: no token is requested.
    group_api.build_groups_settings_service.reset_mock()
    connector = GmailConnector(index_collaborative_inboxes=False)
    connector._creds = MagicMock(spec=ServiceAccountCredentials)
    connector.validate_connector_settings()
    group_api.build_groups_settings_service.assert_not_called()


def test_validation_reads_no_group_when_it_indexes_every_group(
    group_api: MagicMock,
) -> None:
    """Validation runs in a request, and discovery reads every group."""
    connector = GmailConnector()
    connector._creds = MagicMock(spec=ServiceAccountCredentials)
    connector._primary_admin_email = "admin@example.com"

    with patch.object(
        collaborative_inbox, "discover_collaborative_inbox_groups"
    ) as discover:
        connector.validate_connector_settings()

    discover.assert_not_called()
    group_api.is_collaborative_inbox.assert_not_called()


def test_config_normalizes_group_addresses() -> None:
    config = GmailConnectorConfig.model_validate(
        {
            "collaborative_inbox_groups": [
                " Support@Example.com ",
                "",
                _GROUP,
                _OTHER_GROUP,
            ]
        }
    )
    assert config.collaborative_inbox_groups == [_OTHER_GROUP, _GROUP]

    with pytest.raises(ValueError, match="Enter each group as an email address"):
        GmailConnectorConfig.model_validate({"collaborative_inbox_groups": ["support"]})


class _FakeKvStore:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def load(self, key: str) -> Any:
        if key not in self.values:
            raise KvKeyNotFoundError
        return self.values[key]

    def store(self, key: str, val: Any) -> None:
        self.values[key] = val


_INBOX_SETTINGS = {
    "enableCollaborativeInbox": "true",
    "whoCanViewGroup": "ALL_MEMBERS_CAN_VIEW",
}


def _discovered(group_emails: list[str]) -> DiscoveredGroups:
    return DiscoveredGroups(
        view_setting_by_group=dict.fromkeys(group_emails, "ALL_MEMBERS_CAN_VIEW"),
        discovered_at=datetime.now(timezone.utc),
    )


def _directory_with_groups(group_emails: list[str]) -> MagicMock:
    admin_service = MagicMock()
    admin_service.groups.return_value.list.return_value.execute.return_value = {
        "groups": [{"email": email} for email in group_emails]
    }
    return admin_service


def test_discovery_keeps_the_collaborative_inbox_groups_for_a_day() -> None:
    kv_store = _FakeKvStore()
    admin_service = _directory_with_groups(["Support@Example.com", _OTHER_GROUP])

    def discover() -> dict[str, str | None]:
        return discover_collaborative_inbox_groups(
            MagicMock(), admin_service, "Admin@example.com"
        ).view_setting_by_group

    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store),
        patch.object(
            collaborative_inbox,
            "read_group_settings",
            side_effect=lambda _, group_email, __: (
                _INBOX_SETTINGS if group_email == _GROUP else None
            ),
        ) as read_settings,
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            return_value=True,
        ),
    ):
        assert list(discover()) == [_GROUP]
        assert read_settings.call_count == 2

        # The stored answer serves the next run without a settings read.
        assert list(discover()) == [_GROUP]
        assert read_settings.call_count == 2

        (kv_key,) = kv_store.values
        assert kv_key.endswith(":admin@example.com")
        stored = DiscoveredGroups.model_validate(kv_store.values[kv_key])
        stored.discovered_at -= timedelta(days=1, seconds=1)
        kv_store.values[kv_key] = stored.model_dump(mode="json")
        assert list(discover()) == [_GROUP]
        assert read_settings.call_count == 4


def test_discovery_uses_the_last_answer_while_another_run_discovers(
    discovery_lock: MagicMock,
) -> None:
    kv_store = _FakeKvStore()
    stale = _discovered([_GROUP])
    stale.discovered_at -= timedelta(days=2)
    kv_store.values["gmail_collaborative_inbox_groups:admin@example.com"] = (
        stale.model_dump(mode="json")
    )
    discovery_lock.acquire.return_value = False
    admin_service = _directory_with_groups([_GROUP, _OTHER_GROUP])

    with patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store):
        discovered = discover_collaborative_inbox_groups(
            MagicMock(), admin_service, "admin@example.com"
        )

    assert list(discovered.view_setting_by_group) == [_GROUP]
    admin_service.groups.return_value.list.assert_not_called()


def test_discovery_waits_for_the_first_answer_of_another_run(
    discovery_lock: MagicMock,
) -> None:
    kv_store = _FakeKvStore()
    admin_service = _directory_with_groups([_OTHER_GROUP])

    def other_run_finishes(**_: Any) -> bool:
        kv_store.values["gmail_collaborative_inbox_groups:admin@example.com"] = (
            _discovered([_GROUP]).model_dump(mode="json")
        )
        return True

    discovery_lock.acquire.side_effect = lambda **_: (
        discovery_lock.acquire.call_count > 1 and other_run_finishes()
    )

    with patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store):
        discovered = discover_collaborative_inbox_groups(
            MagicMock(), admin_service, "admin@example.com"
        )

    assert list(discovered.view_setting_by_group) == [_GROUP]
    admin_service.groups.return_value.list.assert_not_called()
    discovery_lock.release.assert_called_once()


def test_discovery_wait_stops_at_the_deadline(discovery_lock: MagicMock) -> None:
    discovery_lock.acquire.return_value = False

    def check_deadline() -> None:
        raise TimeoutError("too long")

    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=_FakeKvStore()),
        pytest.raises(TimeoutError),
    ):
        discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP]),
            "admin@example.com",
            check_deadline,
        )


def test_discovery_stores_its_answer_when_the_lock_lease_is_lost(
    discovery_lock: MagicMock,
) -> None:
    """Slow reads of one group can outlast the lease. The reads are made, so
    the answer is stored and the next run does not repeat them."""
    kv_store = _FakeKvStore()
    discovery_lock.extend.side_effect = CacheLockLostError("lease expired")

    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store),
        patch.object(
            collaborative_inbox, "read_group_settings", return_value=_INBOX_SETTINGS
        ),
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            return_value=True,
        ),
    ):
        discovered = discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP, _OTHER_GROUP]),
            "admin@example.com",
        )

    assert list(discovered.view_setting_by_group) == [_GROUP, _OTHER_GROUP]
    assert len(kv_store.values) == 1
    # The lease is gone, so the run does not try to renew it again.
    assert discovery_lock.extend.call_count == 1


def test_discovery_renews_the_lock_for_each_group(discovery_lock: MagicMock) -> None:
    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=_FakeKvStore()),
        patch.object(
            collaborative_inbox,
            "read_group_settings",
            return_value={"enableCollaborativeInbox": "false"},
        ),
    ):
        discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP, _OTHER_GROUP, _MEMBER]),
            "admin@example.com",
        )

    assert discovery_lock.extend.call_count == 3


def test_discovery_stores_nothing_past_its_group_limit() -> None:
    kv_store = _FakeKvStore()

    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store),
        patch.object(
            collaborative_inbox, "read_group_settings", return_value=_INBOX_SETTINGS
        ),
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            return_value=True,
        ),
        patch.object(collaborative_inbox, "_MAX_DISCOVERED_GROUPS", 1),
        pytest.raises(RuntimeError, match="more than 1 Collaborative Inbox groups"),
    ):
        discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP, _OTHER_GROUP]),
            "admin@example.com",
        )

    assert kv_store.values == {}


def test_discovery_logs_the_groups_that_deliver_to_no_mailbox() -> None:
    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=_FakeKvStore()),
        patch.object(
            collaborative_inbox, "read_group_settings", return_value=_INBOX_SETTINGS
        ),
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            side_effect=lambda _, group_email, __: group_email == _GROUP,
        ),
        patch.object(collaborative_inbox.logger, "warning") as warning,
    ):
        discovered = discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP, _OTHER_GROUP]),
            "admin@example.com",
        )

    # A group that no mailbox gets mail from is still indexed as group mail.
    assert list(discovered.view_setting_by_group) == [_GROUP, _OTHER_GROUP]
    (logged,) = warning.call_args_list
    assert logged.args[1:] == (1, _OTHER_GROUP)


def test_lookup_logs_the_listed_groups_that_deliver_to_no_mailbox(
    group_api: MagicMock,  # noqa: ARG001
) -> None:
    with (
        patch.object(
            collaborative_inbox,
            "has_member_with_each_email_delivery",
            side_effect=lambda _, group_email, __: group_email == _GROUP,
        ) as has_delivery,
        patch.object(collaborative_inbox.logger, "warning") as warning,
    ):
        _lookup([_GROUP, _OTHER_GROUP]).warn_of_listed_groups_without_delivery()
        (logged,) = warning.call_args_list
        assert logged.args[1:] == (1, _OTHER_GROUP)

        # Discovery warns of the groups it finds, so the lookup reads none.
        has_delivery.reset_mock()
        CollaborativeInboxLookup(
            MagicMock(), "admin@example.com", None
        ).warn_of_listed_groups_without_delivery()
        has_delivery.assert_not_called()


def test_validation_reads_no_delivery_setting(group_api: MagicMock) -> None:  # noqa: ARG001
    """Validation runs in a request, and a delivery read costs a call per
    member."""
    with patch.object(
        collaborative_inbox, "has_member_with_each_email_delivery"
    ) as has_delivery:
        _group_mail_connector([_GROUP, _OTHER_GROUP]).validate_connector_settings()

    has_delivery.assert_not_called()


def _directory_with_deliveries(
    members: list[dict[str, str]], delivery_by_member_id: dict[str, str]
) -> MagicMock:
    admin_service = MagicMock()
    admin_service.members.return_value.list.return_value.execute.return_value = {
        "members": members
    }

    def get_member(memberKey: str, **_: Any) -> MagicMock:
        request = MagicMock()
        request.execute.return_value = {
            "delivery_settings": delivery_by_member_id[memberKey]
        }
        return request

    admin_service.members.return_value.get.side_effect = get_member
    return admin_service


@pytest.mark.parametrize(
    ("members", "delivery_by_member_id", "expected"),
    [
        # Only a member with a mailbox that the connector reads counts.
        (
            [
                {"id": "1", "email": "digest@example.com", "type": "USER"},
                {"id": "2", "email": "partner@other.com", "type": "USER"},
            ],
            {"1": "DIGEST", "2": "ALL_MAIL"},
            False,
        ),
        (
            [
                {"id": "1", "email": "none@example.com", "type": "USER"},
                {"id": "2", "email": "Each@Example.com", "type": "USER"},
            ],
            {"1": "NONE", "2": "ALL_MAIL"},
            True,
        ),
        # A nested group counts by its own setting.
        (
            [{"id": "1", "email": "tier2@example.com", "type": "GROUP"}],
            {"1": "ALL_MAIL"},
            True,
        ),
        (
            [{"id": "1", "email": "tier2@example.com", "type": "GROUP"}],
            {"1": "NONE"},
            False,
        ),
        # Every user of the account as one member has no setting to read.
        ([{"id": "C01", "type": "CUSTOMER"}], {}, True),
        ([], {}, False),
    ],
)
def test_delivery_needs_a_member_that_gets_each_email(
    members: list[dict[str, str]],
    delivery_by_member_id: dict[str, str],
    expected: bool,
) -> None:
    admin_service = _directory_with_deliveries(members, delivery_by_member_id)

    assert (
        has_member_with_each_email_delivery(admin_service, _GROUP, "example.com")
        is expected
    )


def test_delivery_counts_as_given_when_a_read_fails() -> None:
    """The answer only feeds a warning, so a failed read must not stop the
    run that asks."""
    admin_service = _directory_with_deliveries(
        [{"id": "1", "email": "left@example.com", "type": "USER"}], {}
    )
    request = MagicMock()
    request.execute.side_effect = _http_error(404)
    admin_service.members.return_value.get.side_effect = None
    admin_service.members.return_value.get.return_value = request
    assert has_member_with_each_email_delivery(admin_service, _GROUP, "example.com")

    # The group itself can be deleted after discovery read its settings.
    admin_service.members.return_value.list.return_value.execute.side_effect = (
        _http_error(404)
    )
    assert has_member_with_each_email_delivery(admin_service, _GROUP, "example.com")


def test_delivery_counts_as_given_when_the_members_read_cannot_decide() -> None:
    members = [
        {"id": str(i), "email": f"user{i}@example.com", "type": "USER"}
        for i in range(3)
    ]
    admin_service = _directory_with_deliveries(
        members, {member["id"]: "NONE" for member in members}
    )

    with patch.object(collaborative_inbox, "_MAX_MEMBERS_READ_FOR_DELIVERY", 2):
        assert has_member_with_each_email_delivery(admin_service, _GROUP, "example.com")
    assert admin_service.members.return_value.get.call_count == 2


def test_discovery_stops_at_the_deadline_and_stores_nothing() -> None:
    kv_store = _FakeKvStore()

    def check_deadline() -> None:
        raise TimeoutError("too long")

    with (
        patch.object(collaborative_inbox, "get_kv_store", return_value=kv_store),
        pytest.raises(TimeoutError),
    ):
        discover_collaborative_inbox_groups(
            MagicMock(),
            _directory_with_groups([_GROUP]),
            "admin@example.com",
            check_deadline,
        )

    assert kv_store.values == {}


def test_lookup_without_a_list_uses_every_discovered_group(
    group_api: MagicMock,
) -> None:
    lookup = CollaborativeInboxLookup(MagicMock(), "admin@example.com", None)

    with patch.object(
        collaborative_inbox,
        "discover_collaborative_inbox_groups",
        return_value=_discovered([_GROUP]),
    ) as discover:
        assert lookup.get_groups(_message("m1"), _MEMBER) == [_GROUP]
        assert lookup.get_groups(_message("m2", group=_OTHER_GROUP), _MEMBER) == []
        assert lookup.get_groups_of_member(_MEMBER) == [_GROUP]

    assert discover.call_count == 1
    # Discovery read the setting, so the lookup does not read it again.
    group_api.is_collaborative_inbox.assert_not_called()


def test_lookup_drops_a_discovered_group_that_was_deleted(
    group_api: MagicMock,
) -> None:
    group_api.get_group_members.side_effect = _http_error(404)
    lookup = CollaborativeInboxLookup(MagicMock(), "admin@example.com", None)

    with patch.object(
        collaborative_inbox,
        "discover_collaborative_inbox_groups",
        return_value=_discovered([_GROUP]),
    ):
        assert lookup.get_groups(_message("m1"), _MEMBER) == []


def test_lookup_fails_when_the_members_of_a_discovered_group_are_denied(
    group_api: MagicMock,
) -> None:
    """A denied member listing is not "deleted": the slim listing would list
    no mail of the group and pruning would delete it."""
    group_api.get_group_members.side_effect = _http_error(403)
    lookup = CollaborativeInboxLookup(MagicMock(), "admin@example.com", None)

    with (
        patch.object(
            collaborative_inbox,
            "discover_collaborative_inbox_groups",
            return_value=_discovered([_GROUP]),
        ),
        pytest.raises(HttpError),
    ):
        lookup.get_groups_of_member(_MEMBER)
