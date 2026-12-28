"""Unit tests for SalesforceConnector.reindex and the delta sync with a faked
SOQL layer.

The fake replaces only describe / describe_type / safe_query, so the real
record, child and document-building helpers run."""

import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from simple_salesforce.exceptions import (
    SalesforceAuthenticationFailed,
    SalesforceGeneralError,
    SalesforceMalformedRequest,
)

from onyx.connectors.models import (
    ConnectorFailure,
    Document,
    DocumentFailure,
    EntityFailure,
)
from onyx.connectors.salesforce.connector import SalesforceConnector
from onyx.connectors.salesforce.doc_conversion import ID_PREFIX
from onyx.connectors.salesforce.onyx_salesforce import OnyxSalesforce

ACCOUNT_ID = "001000000000001AAA"
ACCOUNT_ID_15 = "001000000000004"
MISSING_ACCOUNT_ID = "001000000000002AAA"
BROKEN_ACCOUNT_ID = "001000000000003AAA"
CONTACT_ID = "003000000000001AAA"
USER_ID = "005000000000001AAA"
UNKNOWN_PREFIX_ID = "zzz000000000001AAA"

_BIG_OBJECT_RELATIONSHIPS = ("PendingOrderSummaries", "Archives__r")

_WHERE_ID = re.compile(r"WHERE Id = '([A-Za-z0-9]+)'")


def _field(name: str, field_type: str = "string") -> dict[str, Any]:
    return {"name": name, "type": field_type, "sortable": True, "referenceTo": []}


_DESCRIBES: dict[str, dict[str, Any]] = {
    "Account": {
        "queryable": True,
        "fields": [
            _field("Id", "id"),
            _field("Name"),
            _field("LastModifiedDate", "datetime"),
            _field("LastModifiedById", "reference"),
        ],
        "childRelationships": [
            {
                "childSObject": "Contact",
                "relationshipName": "Contacts",
                "field": "AccountId",
            },
            # big objects reject the ORDER BY of the child window subquery
            {
                "childSObject": "PendingOrderSummary",
                "relationshipName": "PendingOrderSummaries",
                "field": "AccountId",
            },
            {
                "childSObject": "Archive__b",
                "relationshipName": "Archives__r",
                "field": "Account__c",
            },
        ],
    },
    "PendingOrderSummary": {
        "queryable": True,
        "fields": [_field("Id", "id"), _field("LastModifiedDate", "datetime")],
        "childRelationships": [],
    },
    "Archive__b": {
        "queryable": True,
        "fields": [_field("Id", "id"), _field("LastModifiedDate", "datetime")],
        "childRelationships": [],
    },
    "Contact": {
        "queryable": True,
        "fields": [
            _field("Id", "id"),
            _field("LastName"),
            _field("LastModifiedDate", "datetime"),
        ],
        "childRelationships": [],
    },
    "User": {
        "queryable": True,
        "fields": [
            _field("Id", "id"),
            _field("FirstName"),
            _field("LastName"),
            _field("Email"),
        ],
        "childRelationships": [],
    },
}


class _FakeSalesforce(OnyxSalesforce):
    def __init__(
        self,
        fail_auth: bool = False,
        owner_error: Exception | None = None,
        undescribable_types: frozenset[str] = frozenset(),
    ) -> None:
        self.sf_instance = "test.my.salesforce.com"
        self.fail_auth = fail_auth
        self.owner_error = owner_error
        self.undescribable_types = undescribable_types
        self.queries: list[str] = []
        self.described: list[str] = []
        self._descriptions = {}

    def describe(self, **_kwargs: Any) -> dict[str, Any]:
        return {
            "sobjects": [
                {"keyPrefix": "001", "name": "Account"},
                {"keyPrefix": "003", "name": "Contact"},
                {"keyPrefix": "005", "name": "User"},
                {"keyPrefix": "00Q", "name": "Lead"},
            ]
        }

    def describe_type(self, name: str) -> Any:
        self.described.append(name)
        if name in self.undescribable_types:
            raise SalesforceMalformedRequest("url", 400, "describe", b"no such type")
        return _DESCRIBES[name]

    def safe_query(self, query: str, **_kwargs: Any) -> dict[str, Any]:
        self.queries.append(query)
        if self.fail_auth:
            raise SalesforceAuthenticationFailed("INVALID_LOGIN", "bad creds")
        if any(rel in query for rel in _BIG_OBJECT_RELATIONSHIPS):
            raise SalesforceGeneralError("url", 500, "query", b"UNKNOWN_EXCEPTION")
        match = _WHERE_ID.search(query)
        if match is None:
            raise AssertionError(f"unexpected query {query}")
        record_id = match.group(1)
        if record_id == BROKEN_ACCOUNT_ID:
            raise SalesforceMalformedRequest("url", 400, "query", b"bad query")
        if record_id == USER_ID:
            if self.owner_error is not None:
                raise self.owner_error
            return {
                "records": [
                    {
                        "Id": USER_ID,
                        "FirstName": "Ada",
                        "LastName": "Lovelace",
                        "Email": "ada@example.com",
                    }
                ]
            }
        if record_id not in (ACCOUNT_ID, ACCOUNT_ID_15):
            return {"records": []}
        if "FROM Contacts" in query:
            return {
                "records": [
                    {
                        "attributes": {"type": "Account"},
                        "Contacts": {
                            "records": [
                                {
                                    "Id": CONTACT_ID,
                                    "LastName": "Doe",
                                    "LastModifiedDate": "2026-01-01T00:00:00.000+0000",
                                }
                            ]
                        },
                    }
                ]
            }
        return {
            "records": [
                {
                    "attributes": {"type": "Account"},
                    "Id": record_id,
                    "Name": "Acme",
                    "LastModifiedDate": "2026-01-02T00:00:00.000+0000",
                    "LastModifiedById": USER_ID,
                }
            ]
        }


def _connector(fake: _FakeSalesforce) -> SalesforceConnector:
    connector = SalesforceConnector(requested_objects=["Account"])
    connector._sf_client = fake
    return connector


def _failures(document_ids: list[str]) -> list[ConnectorFailure]:
    return [
        ConnectorFailure(
            failed_document=DocumentFailure(document_id=document_id),
            failure_message="synthetic",
        )
        for document_id in document_ids
    ]


def _failed_ids(results: list[Any]) -> set[str]:
    return {
        r.failed_document.document_id
        for r in results
        if isinstance(r, ConnectorFailure) and r.failed_document is not None
    }


def test_reindex_rebuilds_parent_with_children() -> None:
    target = f"{ID_PREFIX}{ACCOUNT_ID}"
    results = list(_connector(_FakeSalesforce()).reindex(_failures([target])))

    assert len(results) == 1
    doc = results[0]
    assert isinstance(doc, Document)
    assert doc.id == target
    assert doc.semantic_identifier == "Acme"
    assert doc.metadata["object_type"] == "Account"
    assert doc.external_access is None
    links = [section.link for section in doc.sections]
    assert links == [
        f"https://test.my.salesforce.com/{ACCOUNT_ID}",
        f"https://test.my.salesforce.com/{CONTACT_ID}",
    ]
    assert doc.primary_owners is not None
    assert doc.primary_owners[0].email == "ada@example.com"


def test_reindex_skips_big_object_child_relationships() -> None:
    fake = _FakeSalesforce()
    target = f"{ID_PREFIX}{ACCOUNT_ID}"

    results = list(_connector(fake).reindex(_failures([target])))

    assert [r.id for r in results if isinstance(r, Document)] == [target]
    child_queries = [q for q in fake.queries if "(SELECT" in q]
    assert child_queries
    for query in child_queries:
        assert "FROM Contacts" in query
        for relationship in _BIG_OBJECT_RELATIONSHIPS:
            assert f"FROM {relationship}" not in query


def test_reindex_keeps_input_id_format() -> None:
    target = f"{ID_PREFIX}{ACCOUNT_ID_15}"
    results = list(_connector(_FakeSalesforce()).reindex(_failures([target])))

    assert [r.id for r in results if isinstance(r, Document)] == [target]


def test_reindex_mixed_batch() -> None:
    good = f"{ID_PREFIX}{ACCOUNT_ID}"
    missing = f"{ID_PREFIX}{MISSING_ACCOUNT_ID}"
    broken = f"{ID_PREFIX}{BROKEN_ACCOUNT_ID}"
    out_of_scope = f"{ID_PREFIX}{CONTACT_ID}"
    unknown_prefix = f"{ID_PREFIX}{UNKNOWN_PREFIX_ID}"
    unparseable = "https://example.com/not-salesforce"
    bad_length = f"{ID_PREFIX}001abc"
    entity = ConnectorFailure(
        failed_entity=EntityFailure(entity_id="Account"),
        failure_message="entity",
    )

    results = list(
        _connector(_FakeSalesforce()).reindex(
            _failures(
                [
                    good,
                    missing,
                    broken,
                    out_of_scope,
                    unknown_prefix,
                    unparseable,
                    bad_length,
                ]
            )
            + [entity]
        )
    )

    assert [r.id for r in results if isinstance(r, Document)] == [good]
    assert _failed_ids(results) == {
        missing,
        broken,
        out_of_scope,
        unknown_prefix,
        unparseable,
        bad_length,
    }
    assert len(results) == 7


def test_reindex_raises_on_credential_error() -> None:
    connector = _connector(_FakeSalesforce(fail_auth=True))
    with pytest.raises(SalesforceAuthenticationFailed):
        list(connector.reindex(_failures([f"{ID_PREFIX}{ACCOUNT_ID}"])))


def test_reindex_never_fetches_out_of_scope_type() -> None:
    # the crawl only indexes configured parent types; a Contact id on an
    # Account-only connector must fail without any record query
    fake = _FakeSalesforce()
    target = f"{ID_PREFIX}{CONTACT_ID}"

    results = list(_connector(fake).reindex(_failures([target])))

    assert _failed_ids(results) == {target}
    assert not any(isinstance(r, Document) for r in results)
    assert fake.queries == []


def test_reindex_no_document_targets_makes_no_calls() -> None:
    fake = _FakeSalesforce()
    entity = ConnectorFailure(
        failed_entity=EntityFailure(entity_id="Account"),
        failure_message="entity",
    )

    assert list(_connector(fake).reindex([])) == []
    assert list(_connector(fake).reindex([entity])) == []
    assert fake.queries == []


def test_reindex_type_that_cannot_be_described_fails_only_its_targets() -> None:
    fake = _FakeSalesforce(undescribable_types=frozenset({"Lead"}))
    connector = SalesforceConnector(requested_objects=["Account", "Lead"])
    connector._sf_client = fake
    good = f"{ID_PREFIX}{ACCOUNT_ID}"
    leads = [f"{ID_PREFIX}00Q000000000001AAA", f"{ID_PREFIX}00Q000000000002AAA"]

    results = list(connector.reindex(_failures(leads + [good])))

    assert [r.id for r in results if isinstance(r, Document)] == [good]
    assert _failed_ids(results) == set(leads)
    assert fake.described.count("Lead") == 1


def test_reindex_owner_lookup_raises_run_fatal_errors() -> None:
    fake = _FakeSalesforce(
        owner_error=SalesforceAuthenticationFailed("INVALID_LOGIN", "bad creds")
    )
    with pytest.raises(SalesforceAuthenticationFailed):
        list(_connector(fake).reindex(_failures([f"{ID_PREFIX}{ACCOUNT_ID}"])))


def test_reindex_owner_lookup_other_errors_keep_the_document() -> None:
    fake = _FakeSalesforce(
        owner_error=SalesforceMalformedRequest("url", 400, "query", b"bad query")
    )
    target = f"{ID_PREFIX}{ACCOUNT_ID}"

    results = list(_connector(fake).reindex(_failures([target])))

    docs = [r for r in results if isinstance(r, Document)]
    assert [d.id for d in docs] == [target]
    assert docs[0].primary_owners is None


def test_owner_lookup_error_is_not_kept() -> None:
    fake = _FakeSalesforce(
        owner_error=SalesforceMalformedRequest("url", 400, "query", b"bad query")
    )
    targets = [f"{ID_PREFIX}{ACCOUNT_ID}", f"{ID_PREFIX}{ACCOUNT_ID_15}"]
    docs: list[Document] = []

    for result in _connector(fake).reindex(_failures(targets)):
        assert isinstance(result, Document)
        docs.append(result)
        fake.owner_error = None

    assert docs[0].primary_owners is None
    assert docs[1].primary_owners is not None
    assert docs[1].primary_owners[0].email == "ada@example.com"


def test_delta_sync_reads_each_type_and_user_one_time() -> None:
    """The three steps of a run need the same type descriptions, and one user
    often changes many records."""
    fake = _FakeSalesforce()
    account_ids = [ACCOUNT_ID, "001000000000005AAA", "001000000000006AAA"]
    real_safe_query = fake.safe_query

    def _safe_query(query: str, **kwargs: Any) -> dict[str, Any]:
        for account_id in account_ids:
            query = query.replace(account_id, ACCOUNT_ID)
        return real_safe_query(query, **kwargs)

    def _download_csvs(*, target_dir: str, **_kwargs: Any) -> dict[str, list[str]]:
        path = Path(target_dir) / "Account.changed.csv"
        rows = [f"{i},Acme,2026-01-02T00:00:00.000+0000" for i in account_ids]
        path.write_text("\n".join(["Id,Name,LastModifiedDate", *rows]))
        return {"Account": [str(path)]}

    with (
        patch.object(fake, "safe_query", _safe_query),
        patch(
            "onyx.connectors.salesforce.connector.fetch_all_csvs_in_parallel",
            _download_csvs,
        ),
    ):
        docs = [
            doc
            for batch in _connector(fake).poll_source(0, 1)
            for doc in batch
            if isinstance(doc, Document)
        ]

    assert {doc.id for doc in docs} == {f"{ID_PREFIX}{i}" for i in account_ids}
    for doc in docs:
        assert doc.primary_owners is not None
        assert doc.primary_owners[0].email == "ada@example.com"
    assert sorted(fake.described) == sorted(set(fake.described))
    assert set(fake.described) == {"Account", "Contact", "User"}
    assert len([q for q in fake.queries if "FROM User" in q]) == 1
