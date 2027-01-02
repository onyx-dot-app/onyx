"""The personal index exclusion set becomes a must_not on document_id in
every OpenSearch query that reads IndexFilters."""

from typing import Any

import pytest

from onyx.context.search.models import IndexFilters
from onyx.document_index.interfaces import TenantState
from onyx.document_index.opensearch.schema import DOCUMENT_ID_FIELD_NAME
from onyx.document_index.opensearch.search import DocumentQuery
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA

_TENANT = TenantState(tenant_id=POSTGRES_DEFAULT_SCHEMA, multitenant=False)
_EXCLUDED_CLAUSE = {
    "bool": {"must_not": [{"terms": {DOCUMENT_ID_FIELD_NAME: ["d1", "d2"]}}]}
}


def _filters(excluded: list[str] | None) -> IndexFilters:
    return IndexFilters(access_control_list=None, excluded_document_ids=excluded)


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda filters: DocumentQuery._get_hybrid_search_filters(
                _TENANT, filters, include_hidden=False
            ),
            id="hybrid",
        ),
        pytest.param(
            lambda filters: DocumentQuery.get_random_search_query(
                _TENANT, filters, num_to_retrieve=5
            )["query"]["function_score"]["query"]["bool"]["filter"],
            id="random",
        ),
    ],
)
def test_excluded_documents_are_must_not(build: Any) -> None:
    assert _EXCLUDED_CLAUSE in build(_filters(["d1", "d2"]))


@pytest.mark.parametrize("excluded", [None, []])
def test_no_exclusion_adds_no_clause(excluded: list[str] | None) -> None:
    clauses = DocumentQuery._get_hybrid_search_filters(
        _TENANT, _filters(excluded), include_hidden=False
    )

    assert not any("must_not" in clause.get("bool", {}) for clause in clauses)
