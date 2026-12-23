"""Stack B, F13: the content pairs of the user's window are ORed into the
access clause of every OpenSearch query that reads IndexFilters, in both
access modes."""

from typing import Any

import pytest

from onyx.context.search.models import (
    CCPairAccessFilter,
    CCPairAccessMode,
    IndexFilters,
)
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch.schema import CC_PAIR_IDS_FIELD_NAME
from onyx.document_index.opensearch.search import DocumentQuery
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

_TENANT = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
_CANDIDATES = {"terms": {CC_PAIR_IDS_FIELD_NAME: [5, 6]}}
_CC_PAIR_ACCESS = CCPairAccessFilter(
    mode=CCPairAccessMode.ENFORCE,
    open_cc_pair_ids=[1],
    acl_cc_pair_ids=[],
    user_acl=["user_email:alice@example.com"],
    hidden_restricted_cc_pair_ids=[],
)
_GUARDED = CCPairAccessFilter(
    mode=CCPairAccessMode.BACKFILL_PENDING,
    open_cc_pair_ids=[],
    acl_cc_pair_ids=[],
    user_acl=[],
    hidden_restricted_cc_pair_ids=[9],
)


def _build(filters: IndexFilters) -> list[dict[str, Any]]:
    return DocumentQuery._get_hybrid_search_filters(
        _TENANT, filters, include_hidden=False
    )


def _random(filters: IndexFilters) -> list[dict[str, Any]]:
    return DocumentQuery.get_random_search_query(_TENANT, filters, num_to_retrieve=5)[
        "query"
    ]["function_score"]["query"]["bool"]["filter"]


@pytest.mark.parametrize("build", [_build, _random], ids=["hybrid", "random"])
@pytest.mark.parametrize(
    "cc_pair_access",
    [
        pytest.param(_CC_PAIR_ACCESS, id="cc-pair access"),
        pytest.param(None, id="acl"),
        pytest.param(_GUARDED, id="acl with restricted guard"),
    ],
)
def test_candidates_are_ored_into_the_access_clause(
    build: Any, cc_pair_access: CCPairAccessFilter | None
) -> None:
    filters = IndexFilters(
        access_control_list=["user_email:alice@example.com"],
        cc_pair_access=cc_pair_access,
        recheck_candidate_cc_pair_ids=[5, 6],
    )

    clauses = build(filters)
    baseline = build(filters.model_copy(update={"recheck_candidate_cc_pair_ids": None}))

    access_clauses = [clause for clause in baseline if clause not in clauses]
    assert access_clauses
    expected = {
        "bool": {
            "should": [{"bool": {"filter": access_clauses}}, _CANDIDATES],
            "minimum_should_match": 1,
        }
    }
    assert [clause for clause in clauses if clause not in baseline] == [expected]


@pytest.mark.parametrize(
    "filters",
    [
        pytest.param(
            IndexFilters(
                access_control_list=["user_email:alice@example.com"],
                recheck_candidate_cc_pair_ids=[],
            ),
            id="no candidates",
        ),
        pytest.param(
            IndexFilters(access_control_list=None, recheck_candidate_cc_pair_ids=[5]),
            id="no access control list",
        ),
    ],
)
def test_candidates_change_nothing_without_an_access_clause_to_widen(
    filters: IndexFilters,
) -> None:
    assert _build(filters) == _build(
        filters.model_copy(update={"recheck_candidate_cc_pair_ids": None})
    )
