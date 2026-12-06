import math
import random
from datetime import datetime, timedelta, timezone
from typing import Any, TypeAlias, TypeVar

from onyx.configs.app_configs import (
    DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S,
    OPENSEARCH_EXPLAIN_ENABLED,
    OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED,
    OPENSEARCH_PROFILING_DISABLED,
)
from onyx.configs.constants import INDEX_SEPARATOR, DocumentSource
from onyx.context.search.models import (
    CCPairAccessFilter,
    CCPairAccessMode,
    IndexFilters,
    Tag,
    TimeRange,
)
from onyx.db.enums import VectorQuantization
from onyx.document_index.interfaces import (
    ContentMatchDateField,
    ContentMatchKey,
    ContentMatchRequest,
    TenantState,
)
from onyx.document_index.opensearch.constants import (
    ASSUMED_DOCUMENT_AGE_DAYS,
    DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES,
    DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW,
    DOCUMENT_ID_AGGREGATION_NAME,
    DOCUMENT_ID_AGGREGATION_SOURCE,
    HYBRID_SEARCH_NORMALIZATION_PIPELINE,
    LUCENE_SCALAR_QUANTIZATION,
    HybridSearchNormalizationPipeline,
)
from onyx.document_index.opensearch.schema import (
    ACCESS_CONTROL_LIST_FIELD_NAME,
    ANCESTOR_HIERARCHY_NODE_IDS_FIELD_NAME,
    CC_PAIR_IDS_FIELD_NAME,
    CHUNK_INDEX_FIELD_NAME,
    CONTENT_FIELD_NAME,
    CONTENT_VECTOR_FIELD_NAME,
    CREATED_AT_FIELD_NAME,
    DOCUMENT_ID_FIELD_NAME,
    DOCUMENT_SETS_FIELD_NAME,
    HIDDEN_FIELD_NAME,
    LAST_UPDATED_FIELD_NAME,
    MAX_CHUNK_SIZE_FIELD_NAME,
    METADATA_LIST_FIELD_NAME,
    PERSONAS_FIELD_NAME,
    PUBLIC_FIELD_NAME,
    SOURCE_TYPE_FIELD_NAME,
    TENANT_ID_FIELD_NAME,
    TITLE_FIELD_NAME,
    TITLE_VECTOR_FIELD_NAME,
    USER_PROJECTS_FIELD_NAME,
    WRITTEN_BY_PORT_FIELD_NAME,
)
from onyx.utils.datetime import datetime_to_utc

# See https://docs.opensearch.org/latest/query-dsl/term/terms/.
MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY = 65_536


_T = TypeVar("_T")
TermsQuery: TypeAlias = dict[str, dict[str, list[_T]]]
TermQuery: TypeAlias = dict[str, dict[str, dict[str, _T]]]


# TODO(andrei): Turn all magic dictionaries to pydantic models.


def _get_enforced_cc_pair_access(
    index_filters: IndexFilters,
) -> CCPairAccessFilter | None:
    cc_pair_access = index_filters.cc_pair_access
    if cc_pair_access is None or cc_pair_access.mode != CCPairAccessMode.ENFORCE:
        return None
    return cc_pair_access


CONTENT_MATCH_DATE_FIELD_NAMES = {
    ContentMatchDateField.UPDATED: LAST_UPDATED_FIELD_NAME,
    ContentMatchDateField.CREATED: CREATED_AT_FIELD_NAME,
}


def _get_after_content_match_key_filter(
    date_field_name: str, descending: bool, after: ContentMatchKey
) -> dict[str, Any]:
    """Matches the documents after `after` in a content listing's order: the
    date with missing dates last, then the document ID in the same
    direction."""
    after_id = {
        "range": {
            DOCUMENT_ID_FIELD_NAME: {"lt" if descending else "gt": after.document_id}
        }
    }
    no_date = {"bool": {"must_not": [{"exists": {"field": date_field_name}}]}}
    if after.date is None:
        return {"bool": {"filter": [no_date, after_id]}}
    seconds = int(after.date.timestamp())
    return {
        "bool": {
            "should": [
                {"range": {date_field_name: {"lt" if descending else "gt": seconds}}},
                {"bool": {"filter": [{"term": {date_field_name: seconds}}, after_id]}},
                no_date,
            ],
            "minimum_should_match": 1,
        }
    }


# Normalization pipelines combine document scores from multiple query clauses.
# The number and ordering of weights should match the query clauses. The values
# of the weights should sum to 1.
def _get_hybrid_search_normalization_weights() -> list[float]:
    # NOTE: It is critical that the order of these weights matches the order
    # of the sub-queries in the hybrid search.
    search_content_vector_weight: float = 0.5
    # Single keyword weight for both title and content.
    search_keyword_weight: float = 0.5
    hybrid_search_normalization_weights: list[float] = [
        search_content_vector_weight,
        search_keyword_weight,
    ]

    if sum(hybrid_search_normalization_weights) != 1.0:
        raise RuntimeError(
            "Bug: Hybrid search normalization weights do not sum to 1.0."
        )

    return hybrid_search_normalization_weights


def get_min_max_normalization_pipeline_name_and_config() -> tuple[str, dict[str, Any]]:
    min_max_normalization_pipeline_name = "normalization_pipeline_min_max"
    min_max_normalization_pipeline_config: dict[str, Any] = {
        "description": "Normalization for keyword and vector scores using min-max",
        "phase_results_processors": [
            {
                # https://docs.opensearch.org/latest/search-plugins/search-pipelines/normalization-processor/
                "normalization-processor": {
                    "normalization": {"technique": "min_max"},
                    "combination": {
                        "technique": "arithmetic_mean",
                        "parameters": {
                            "weights": _get_hybrid_search_normalization_weights()
                        },
                    },
                }
            }
        ],
    }
    return min_max_normalization_pipeline_name, min_max_normalization_pipeline_config


def get_zscore_normalization_pipeline_name_and_config() -> tuple[str, dict[str, Any]]:
    zscore_normalization_pipeline_name = "normalization_pipeline_zscore"
    zscore_normalization_pipeline_config: dict[str, Any] = {
        "description": "Normalization for keyword and vector scores using z-score",
        "phase_results_processors": [
            {
                # https://docs.opensearch.org/latest/search-plugins/search-pipelines/normalization-processor/
                "normalization-processor": {
                    "normalization": {"technique": "z_score"},
                    "combination": {
                        "technique": "arithmetic_mean",
                        "parameters": {
                            "weights": _get_hybrid_search_normalization_weights()
                        },
                    },
                }
            }
        ],
    }
    return zscore_normalization_pipeline_name, zscore_normalization_pipeline_config


def get_normalization_pipeline_name_and_config() -> tuple[str, dict[str, Any]]:
    if (
        HYBRID_SEARCH_NORMALIZATION_PIPELINE
        is HybridSearchNormalizationPipeline.MIN_MAX
    ):
        return get_min_max_normalization_pipeline_name_and_config()
    elif (
        HYBRID_SEARCH_NORMALIZATION_PIPELINE is HybridSearchNormalizationPipeline.ZSCORE
    ):
        return get_zscore_normalization_pipeline_name_and_config()
    else:
        raise ValueError(
            f"Bug: Unhandled hybrid search normalization pipeline: {HYBRID_SEARCH_NORMALIZATION_PIPELINE}."
        )


# Fields that identify a chunk within a tenant, read from doc values.
CHUNK_KEY_FIELD_NAMES = (
    DOCUMENT_ID_FIELD_NAME,
    CHUNK_INDEX_FIELD_NAME,
    MAX_CHUNK_SIZE_FIELD_NAME,
)


class DocumentQuery:
    """
    TODO(andrei): Implement multi-phase search strategies.
    TODO(andrei): Implement document boost.
    TODO(andrei): Implement document age.
    """

    @staticmethod
    def get_from_document_id_query(
        document_id: str | None,
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
        max_chunk_size: int,
        min_chunk_index: int | None,
        max_chunk_index: int | None,
        get_full_document: bool = True,
    ) -> dict[str, Any]:
        """
        Returns a final search query which gets chunks from a given document ID.

        This query can be directly supplied to the OpenSearch client.

        TODO(andrei): Currently capped at 10k results. Implement scroll/point in
        time for results so that we can return arbitrarily-many IDs.

        Args:
            document_id: Onyx document ID. Notably not an OpenSearch document
                ID, which points to what Onyx would refer to as a chunk. If
                None, index_filters.attached_document_ids selects the documents.
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters for the document retrieval query.
            include_hidden: Whether to include hidden documents.
            max_chunk_size: Document chunks are categorized by the maximum
                number of tokens they can hold. This parameter specifies the
                maximum size category of document chunks to retrieve.
            min_chunk_index: The minimum chunk index to retrieve, inclusive. If
                None, no minimum chunk index will be applied.
            max_chunk_index: The maximum chunk index to retrieve, inclusive. If
                None, no maximum chunk index will be applied.
            get_full_document: Whether to get the full document body. If False,
                OpenSearch will only return the matching document chunk IDs plus
                metadata; the source data will be omitted from the response. Use
                this for performance optimization if OpenSearch IDs are
                sufficient. Defaults to True.

        Returns:
            A dictionary representing the final ID search query.
        """
        filter_clauses = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=include_hidden,
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=min_chunk_index,
            max_chunk_index=max_chunk_index,
            max_chunk_size=max_chunk_size,
            document_id=document_id,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
        )
        final_get_ids_query: dict[str, Any] = {
            "query": {"bool": {"filter": filter_clauses}},
            # We include this to make sure OpenSearch does not revert to
            # returning some number of results less than the index max allowed
            # return size.
            "size": DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW,
            # By default exclude retrieving the vector fields in order to save
            # on retrieval cost as we don't need them upstream.
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }
        if not get_full_document:
            # If we explicitly do not want the underlying document, we will only
            # retrieve IDs.
            final_get_ids_query["_source"] = False
        if not OPENSEARCH_PROFILING_DISABLED:
            final_get_ids_query["profile"] = True

        return final_get_ids_query

    @staticmethod
    def delete_from_document_id_query(
        document_id: str,
        tenant_state: TenantState,
    ) -> dict[str, Any]:
        """
        Returns a final search query which deletes chunks from a given document
        ID.

        This query can be directly supplied to the OpenSearch client.

        Intended to be supplied to the OpenSearch client's delete_by_query
        method.

        TODO(andrei): There is no limit to the number of document chunks that
        can be deleted by this query. This could get expensive. Consider
        implementing batching.

        Args:
            document_id: Onyx document ID. Notably not an OpenSearch document
                ID, which points to what Onyx would refer to as a chunk.
            tenant_state: Tenant state containing the tenant ID.

        Returns:
            A dictionary representing the final delete query.
        """
        filter_clauses = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            # Delete hidden docs too.
            include_hidden=True,
            access_control_list=None,
            cc_pair_access=None,
            source_types=[],
            tags=[],
            document_sets=[],
            project_id_filter=None,
            persona_id_filter=None,
            created_at_range=None,
            updated_at_range=None,
            min_chunk_index=None,
            max_chunk_index=None,
            max_chunk_size=None,
            document_id=document_id,
        )
        final_delete_query: dict[str, Any] = {
            "query": {"bool": {"filter": filter_clauses}},
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }
        if not OPENSEARCH_PROFILING_DISABLED:
            final_delete_query["profile"] = True

        return final_delete_query

    @staticmethod
    def delete_from_document_ids_query(
        document_ids: list[str],
        tenant_state: TenantState,
    ) -> dict[str, Any]:
        """Delete-by-query matching every chunk, hidden or not, of the given
        documents in this tenant."""
        filter_clauses: list[dict[str, Any]] = [
            {"terms": {DOCUMENT_ID_FIELD_NAME: list(document_ids)}},
        ]
        # Single-tenant indices have no tenant_id field. Mirror _get_search_filters.
        if tenant_state.multitenant:
            filter_clauses.append(
                {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_state.tenant_id}}}
            )
        final_delete_query: dict[str, Any] = {
            "query": {"bool": {"filter": filter_clauses}},
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }
        if not OPENSEARCH_PROFILING_DISABLED:
            final_delete_query["profile"] = True

        return final_delete_query

    @staticmethod
    def delete_port_written_chunks_query(
        document_ids: list[str],
        tenant_state: TenantState,
    ) -> dict[str, Any]:
        """Delete-by-query matching only PORT-written chunks (written_by_port=true) of the
        given documents in this tenant. The orphan sweep uses it to remove a resurrected
        doc while leaving a legitimately re-added one (its forward-written chunks are
        unmarked) untouched — so no Postgres re-check is needed."""
        filter_clauses: list[dict[str, Any]] = [
            {"terms": {DOCUMENT_ID_FIELD_NAME: list(document_ids)}},
            {"term": {WRITTEN_BY_PORT_FIELD_NAME: {"value": True}}},
        ]
        # Single-tenant indices have no tenant_id field (added only in multitenant mode);
        # a term on the unmapped field would match zero docs. Mirror _get_search_filters.
        if tenant_state.multitenant:
            filter_clauses.append(
                {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_state.tenant_id}}}
            )
        final_delete_query: dict[str, Any] = {
            "query": {"bool": {"filter": filter_clauses}},
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }
        if not OPENSEARCH_PROFILING_DISABLED:
            final_delete_query["profile"] = True

        return final_delete_query

    @staticmethod
    def set_cc_pair_ids_query(
        doc_id_to_cc_pair_ids: dict[str, list[int]],
        tenant_state: TenantState,
    ) -> dict[str, Any]:
        """Update-by-query that sets cc_pair_ids on every chunk of the given
        documents in this tenant, each document to its own list."""
        filter_clauses: list[dict[str, Any]] = [
            {"terms": {DOCUMENT_ID_FIELD_NAME: list(doc_id_to_cc_pair_ids)}},
        ]
        # Single-tenant indices have no tenant_id field. Mirror _get_search_filters.
        if tenant_state.multitenant:
            filter_clauses.append(
                {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_state.tenant_id}}}
            )
        return {
            "query": {"bool": {"filter": filter_clauses}},
            "script": {
                "lang": "painless",
                "source": (
                    f"ctx._source.{CC_PAIR_IDS_FIELD_NAME} = "
                    f"params.ids_by_doc[ctx._source.{DOCUMENT_ID_FIELD_NAME}];"
                ),
                "params": {"ids_by_doc": doc_id_to_cc_pair_ids},
            },
        }

    @staticmethod
    def get_cc_pair_access_shadow_query(
        tenant_state: TenantState,
        index_filters: IndexFilters,
        cc_pair_access: CCPairAccessFilter,
        visible_to_old_filter_only: bool,
        num_hits: int,
        timeout_s: int,
        document_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Returns a chunk ID query for chunks where the old ACL filter and the
        cc-pair access filter disagree, within the scope of the other filters.

        Args:
            visible_to_old_filter_only: If True, finds chunks the old filter
                shows and the cc-pair filter hides. If False, the reverse.
            num_hits: The maximum number of chunk IDs to return.
            timeout_s: The OpenSearch query timeout.
            document_ids: If given, limits the comparison to these documents.
        """

        def _filters(
            filter_cc_pair_access: CCPairAccessFilter | None,
        ) -> list[dict[str, Any]]:
            return DocumentQuery._get_search_filters(
                tenant_state=tenant_state,
                include_hidden=False,
                access_control_list=index_filters.access_control_list,
                cc_pair_access=filter_cc_pair_access,
                restricted_cc_pair_guard=cc_pair_access,
                source_types=index_filters.source_type or [],
                tags=index_filters.tags or [],
                document_sets=index_filters.document_set or [],
                project_id_filter=index_filters.project_id_filter,
                persona_id_filter=index_filters.persona_id_filter,
                created_at_range=index_filters.created_at_range,
                updated_at_range=index_filters.updated_at_range,
                min_chunk_index=None,
                max_chunk_index=None,
                attached_document_ids=index_filters.attached_document_ids,
                hierarchy_node_ids=index_filters.hierarchy_node_ids,
                forced_document_sets=index_filters.forced_document_set,
            )

        # The two filter lists differ only in the access clause.
        old_filters = _filters(None)
        new_filters = _filters(cc_pair_access)
        included, excluded = (
            (old_filters, new_filters)
            if visible_to_old_filter_only
            else (new_filters, old_filters)
        )
        if document_ids is not None:
            included = [
                *included,
                {"terms": {DOCUMENT_ID_FIELD_NAME: document_ids}},
            ]
        return {
            "query": {
                "bool": {
                    "filter": included,
                    "must_not": [{"bool": {"filter": excluded}}],
                }
            },
            "size": num_hits,
            "_source": False,
            "timeout": f"{timeout_s}s",
        }

    @staticmethod
    def _get_content_match_filters(
        request: ContentMatchRequest, tenant_state: TenantState
    ) -> list[dict[str, Any]]:
        """The search filters, the content phrases and the document IDs of a
        content match, as filter clauses: matching needs no scores."""
        if not request.phrases:
            raise ValueError("A content match needs at least one phrase.")
        index_filters = request.filters
        filters = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=False,
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=None,
            max_chunk_index=None,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
            forced_document_sets=index_filters.forced_document_set,
        )
        filters.append(
            {
                "bool": {
                    "should": [
                        {"match_phrase": {CONTENT_FIELD_NAME: phrase}}
                        for phrase in request.phrases
                    ],
                    "minimum_should_match": 1,
                }
            }
        )
        if request.document_ids is not None:
            if len(request.document_ids) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Bug: {len(request.document_ids)} document IDs is more than a "
                    f"terms query allows ({MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY})."
                )
            filters.append({"terms": {DOCUMENT_ID_FIELD_NAME: request.document_ids}})
        # The index stores floor(t) seconds. These bounds keep every document
        # whose exact date is in the window.
        updated_range: dict[str, int] = {}
        if request.updated_after is not None:
            updated_range["gte"] = math.floor(
                datetime_to_utc(request.updated_after).timestamp()
            )
        if request.updated_before is not None:
            updated_range["lt"] = math.ceil(
                datetime_to_utc(request.updated_before).timestamp()
            )
        if updated_range:
            filters.append({"range": {LAST_UPDATED_FIELD_NAME: updated_range}})
        if request.restricted_sources:
            # Chunks without cc-pair IDs (indexed before the field) never
            # match a restricted source.
            filters.append(
                {
                    "bool": {
                        "should": [
                            {
                                "bool": {
                                    "must_not": [
                                        {
                                            "terms": {
                                                SOURCE_TYPE_FIELD_NAME: [
                                                    source.value
                                                    for source in request.restricted_sources
                                                ]
                                            }
                                        }
                                    ]
                                }
                            },
                            {
                                "terms": {
                                    CC_PAIR_IDS_FIELD_NAME: request.restricted_source_cc_pair_ids
                                }
                            },
                        ],
                        "minimum_should_match": 1,
                    }
                }
            )
        return filters

    @staticmethod
    def get_content_match_query(
        request: ContentMatchRequest,
        tenant_state: TenantState,
        date_field: ContentMatchDateField,
        descending: bool,
        after: ContentMatchKey | None,
        limit: int,
    ) -> dict[str, Any]:
        """Returns a query for one page of the documents that match by content.

        The matching chunks collapse to one hit per document, and each hit
        returns only the document ID and date, as doc values. The query starts
        after `after` in the sort order, so no result window limits how deep a
        listing can page.
        """
        if limit > DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW:
            raise ValueError(
                f"Bug: limit ({limit}) is greater than the current maximum allowed "
                f"result window ({DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW})."
            )
        date_field_name = CONTENT_MATCH_DATE_FIELD_NAMES[date_field]
        filters = DocumentQuery._get_content_match_filters(request, tenant_state)
        if after is not None:
            filters.append(
                _get_after_content_match_key_filter(date_field_name, descending, after)
            )
        order = "desc" if descending else "asc"
        return {
            "query": {"bool": {"filter": filters}},
            "size": limit,
            "collapse": {"field": DOCUMENT_ID_FIELD_NAME},
            "sort": [
                {date_field_name: {"order": order, "missing": "_last"}},
                {DOCUMENT_ID_FIELD_NAME: {"order": order}},
            ],
            "_source": False,
            "docvalue_fields": [
                DOCUMENT_ID_FIELD_NAME,
                {"field": date_field_name, "format": "epoch_second"},
            ],
            "track_total_hits": False,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }

    @staticmethod
    def get_content_count_query(
        request: ContentMatchRequest,
        tenant_state: TenantState,
        after_document_id: str | None,
        page_size: int,
    ) -> dict[str, Any]:
        """Returns a query for one page of the distinct IDs of the documents
        that match by content, in ID order, from a composite aggregation."""
        composite: dict[str, Any] = {
            "size": page_size,
            "sources": [
                {
                    DOCUMENT_ID_AGGREGATION_SOURCE: {
                        "terms": {"field": DOCUMENT_ID_FIELD_NAME}
                    }
                }
            ],
        }
        if after_document_id is not None:
            composite["after"] = {DOCUMENT_ID_AGGREGATION_SOURCE: after_document_id}
        return {
            "query": {
                "bool": {
                    "filter": DocumentQuery._get_content_match_filters(
                        request, tenant_state
                    )
                }
            },
            "size": 0,
            "track_total_hits": False,
            "aggs": {DOCUMENT_ID_AGGREGATION_NAME: {"composite": composite}},
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
        }

    @staticmethod
    def get_hybrid_search_query(
        query_text: str,
        query_vector: list[float],
        num_hits: int,
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
        vector_quantization: VectorQuantization = VectorQuantization.NONE,
        chunk_keys_only: bool = False,
    ) -> dict[str, Any]:
        """Returns a final hybrid search query.

        NOTE: This query can be directly supplied to the OpenSearch client, but
        it MUST be supplied in addition to a search pipeline. The results from
        hybrid search are not meaningful without that step.

        TODO(andrei): There is some duplicated logic in this function with
        others in this file.

        Args:
            query_text: The text to query for.
            query_vector: The vector embedding of the text to query for.
            num_hits: The final number of hits to return.
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters for the hybrid search query.
            include_hidden: Whether to include hidden documents.
            vector_quantization: Quantization of the index vector fields. Sets
                the rescoring of the vector subqueries.
            chunk_keys_only: Return only the chunk key fields, read from doc
                values, instead of the stored source. Highlighting and explain
                are left out of this query; get_from_chunk_keys_query
                highlights the top hits.

        Returns:
            A dictionary representing the final hybrid search query.
        """
        # WARNING: Profiling does not work with hybrid search; do not add it at
        # this level. See https://github.com/opensearch-project/neural-search/issues/1255

        if num_hits > DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW:
            raise ValueError(
                f"Bug: num_hits ({num_hits}) is greater than the current maximum allowed "
                f"result window ({DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW})."
            )

        # TODO(andrei, yuhong): We can tune this more dynamically based on
        # num_hits.
        max_results_per_subquery = DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES

        hybrid_search_subqueries = DocumentQuery._get_hybrid_search_subqueries(
            query_text,
            query_vector,
            vector_quantization,
            vector_candidates=max_results_per_subquery,
        )
        hybrid_search_filters = DocumentQuery._get_hybrid_search_filters(
            tenant_state=tenant_state,
            index_filters=index_filters,
            include_hidden=include_hidden,
        )

        # See https://docs.opensearch.org/latest/query-dsl/compound/hybrid/
        hybrid_search_query: dict[str, Any] = {
            "hybrid": {
                "queries": hybrid_search_subqueries,
                # Max results per subquery per shard before aggregation. Ensures
                # keyword and vector subqueries contribute equally to the
                # candidate pool for hybrid fusion.
                # Sources:
                # https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/pagination/
                # https://opensearch.org/blog/navigating-pagination-in-hybrid-queries-with-the-pagination_depth-parameter/
                "pagination_depth": max_results_per_subquery,
                # Applied to all the sub-queries independently (this avoids
                # subqueries having a lot of results thrown out during
                # aggregation).
                # Sources:
                # https://docs.opensearch.org/latest/query-dsl/compound/hybrid/
                # https://opensearch.org/blog/introducing-common-filter-support-for-hybrid-search-queries
                # Does AND for each filter in the list.
                "filter": {"bool": {"filter": hybrid_search_filters}},
            }
        }

        final_hybrid_search_body: dict[str, Any] = {
            "query": hybrid_search_query,
            "size": num_hits,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            # Exclude retrieving the vector fields in order to save on
            # retrieval cost as we don't need them upstream.
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
        }

        if chunk_keys_only:
            # On a single-shard index, OpenSearch fetches every hybrid candidate
            # (up to pagination_depth per subquery) before the normalization
            # processor keeps the top num_hits. Reading no stored fields, not
            # even _id, keeps that fetch to a few bytes of doc values per
            # candidate; the caller fetches the source of the top hits.
            del final_hybrid_search_body["_source"]
            final_hybrid_search_body["stored_fields"] = "_none_"
            final_hybrid_search_body["docvalue_fields"] = list(CHUNK_KEY_FIELD_NAMES)
            return final_hybrid_search_body

        if not OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED:
            final_hybrid_search_body["highlight"] = (
                DocumentQuery._get_match_highlights_configuration()
            )

        # Explain is for scoring breakdowns. Setting this significantly
        # increases query latency.
        if OPENSEARCH_EXPLAIN_ENABLED:
            final_hybrid_search_body["explain"] = True

        return final_hybrid_search_body

    @staticmethod
    def _get_hybrid_search_filters(
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
    ) -> list[dict[str, Any]]:
        """Returns the filters of a hybrid search.

        The source fetch for the top hits of a keys-only hybrid search applies
        the same filters, so a chunk whose access changed between the two
        requests is not returned.
        """
        return DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=include_hidden,
            # TODO(andrei): We've done no filtering for PUBLIC_DOC_PAT up to
            # now. This should not cause any issues but it can introduce
            # redundant filters in queries that may affect performance.
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=None,
            max_chunk_index=None,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
            forced_document_sets=index_filters.forced_document_set,
        )

    @staticmethod
    def get_from_chunk_keys_query(
        chunk_keys: list[tuple[str, int, int]],
        query_text: str,
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
    ) -> dict[str, Any]:
        """Returns a query for the top hits of a keys-only hybrid search.

        Applies the hybrid search filters again, so a chunk whose access or
        hidden state changed after the hybrid search is not returned. Match
        highlights use the keyword subquery of the hybrid search, the only
        subquery with terms.

        Args:
            chunk_keys: (document_id, chunk_index, max_chunk_size) of each
                chunk to get.
            query_text: The text of the hybrid search.
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters of the hybrid search.
            include_hidden: Whether the hybrid search included hidden
                documents.

        Returns:
            A dictionary representing the final chunk retrieval query.
        """
        chunk_clauses: list[dict[str, Any]] = [
            {
                "bool": {
                    "filter": [
                        {"term": {DOCUMENT_ID_FIELD_NAME: {"value": document_id}}},
                        {"term": {CHUNK_INDEX_FIELD_NAME: {"value": chunk_index}}},
                        {
                            "term": {
                                MAX_CHUNK_SIZE_FIELD_NAME: {"value": max_chunk_size}
                            }
                        },
                    ]
                }
            }
            for document_id, chunk_index, max_chunk_size in chunk_keys
        ]
        query: dict[str, Any] = {
            "bool": {
                "should": chunk_clauses,
                "minimum_should_match": 1,
                "filter": DocumentQuery._get_hybrid_search_filters(
                    tenant_state=tenant_state,
                    index_filters=index_filters,
                    include_hidden=include_hidden,
                ),
            }
        }
        final_chunk_keys_query: dict[str, Any] = {
            "query": query,
            "size": len(chunk_keys),
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
        }
        if not OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED:
            final_chunk_keys_query["highlight"] = {
                **DocumentQuery._get_match_highlights_configuration(),
                "highlight_query": DocumentQuery._get_title_content_combined_keyword_search_query(
                    query_text
                ),
            }
        return final_chunk_keys_query

    @staticmethod
    def get_keyword_search_query(
        query_text: str,
        num_hits: int,
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
    ) -> dict[str, Any]:
        """Returns a final keyword search query.

        This query can be directly supplied to the OpenSearch client.

        TODO(andrei): There is some duplicated logic in this function with
        others in this file.

        Args:
            query_text: The text to query for.
            num_hits: The final number of hits to return.
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters for the keyword search query.
            include_hidden: Whether to include hidden documents.

        Returns:
            A dictionary representing the final keyword search query.
        """
        if num_hits > DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW:
            raise ValueError(
                f"Bug: num_hits ({num_hits}) is greater than the current maximum allowed "
                f"result window ({DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW})."
            )

        keyword_search_filters = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=include_hidden,
            # TODO(andrei): We've done no filtering for PUBLIC_DOC_PAT up to
            # now. This should not cause any issues but it can introduce
            # redundant filters in queries that may affect performance.
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=None,
            max_chunk_index=None,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
            forced_document_sets=index_filters.forced_document_set,
        )

        keyword_search_query = (
            DocumentQuery._get_title_content_combined_keyword_search_query(
                query_text, search_filters=keyword_search_filters
            )
        )

        final_keyword_search_query: dict[str, Any] = {
            "query": keyword_search_query,
            "size": num_hits,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            # Exclude retrieving the vector fields in order to save on
            # retrieval cost as we don't need them upstream.
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
        }

        if not OPENSEARCH_MATCH_HIGHLIGHTS_DISABLED:
            final_keyword_search_query["highlight"] = (
                DocumentQuery._get_match_highlights_configuration()
            )

        if not OPENSEARCH_PROFILING_DISABLED:
            final_keyword_search_query["profile"] = True

        # Explain is for scoring breakdowns. Setting this significantly
        # increases query latency.
        if OPENSEARCH_EXPLAIN_ENABLED:
            final_keyword_search_query["explain"] = True

        return final_keyword_search_query

    @staticmethod
    def get_semantic_search_query(
        query_embedding: list[float],
        num_hits: int,
        tenant_state: TenantState,
        index_filters: IndexFilters,
        include_hidden: bool,
        vector_quantization: VectorQuantization = VectorQuantization.NONE,
    ) -> dict[str, Any]:
        """Returns a final semantic search query.

        This query can be directly supplied to the OpenSearch client.

        TODO(andrei): There is some duplicated logic in this function with
        others in this file.

        Args:
            query_embedding: The vector embedding of the text to query for.
            num_hits: The final number of hits to return.
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters for the semantic search query.
            include_hidden: Whether to include hidden documents.
            vector_quantization: Quantization of the index vector fields. Sets
                the rescoring of the vector query.

        Returns:
            A dictionary representing the final semantic search query.
        """
        if num_hits > DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW:
            raise ValueError(
                f"Bug: num_hits ({num_hits}) is greater than the current maximum allowed "
                f"result window ({DEFAULT_OPENSEARCH_MAX_RESULT_WINDOW})."
            )

        semantic_search_filters = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=include_hidden,
            # TODO(andrei): We've done no filtering for PUBLIC_DOC_PAT up to
            # now. This should not cause any issues but it can introduce
            # redundant filters in queries that may affect performance.
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=None,
            max_chunk_index=None,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
            forced_document_sets=index_filters.forced_document_set,
        )

        semantic_search_query = (
            DocumentQuery._get_content_vector_similarity_search_query(
                query_embedding,
                vector_quantization,
                vector_candidates=num_hits,
                search_filters=semantic_search_filters,
            )
        )

        final_semantic_search_query: dict[str, Any] = {
            "query": semantic_search_query,
            "size": num_hits,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            # Exclude retrieving the vector fields in order to save on
            # retrieval cost as we don't need them upstream.
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
        }

        if not OPENSEARCH_PROFILING_DISABLED:
            final_semantic_search_query["profile"] = True

        # Explain is for scoring breakdowns. Setting this significantly
        # increases query latency.
        if OPENSEARCH_EXPLAIN_ENABLED:
            final_semantic_search_query["explain"] = True

        return final_semantic_search_query

    @staticmethod
    def get_pre_swap_warmup_query(
        query_embedding: list[float],
        num_hits: int,
        vector_quantization: VectorQuantization,
    ) -> dict[str, Any]:
        """Returns an unfiltered vector query that returns only chunk keys.

        It reads the same vector and graph files as a semantic search, so it
        loads them into memory, but it reads no chunk source.
        """
        return {
            "query": DocumentQuery._get_content_vector_similarity_search_query(
                query_embedding, vector_quantization, vector_candidates=num_hits
            ),
            "size": num_hits,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            "stored_fields": "_none_",
            "docvalue_fields": list(CHUNK_KEY_FIELD_NAMES),
        }

    @staticmethod
    def get_random_search_query(
        tenant_state: TenantState,
        index_filters: IndexFilters,
        num_to_retrieve: int,
    ) -> dict[str, Any]:
        """Returns a final search query that gets document chunks randomly.

        Args:
            tenant_state: Tenant state containing the tenant ID.
            index_filters: Filters for the random search query.
            num_to_retrieve: Number of document chunks to retrieve.

        Returns:
            A dictionary representing the final random search query.
        """
        search_filters = DocumentQuery._get_search_filters(
            tenant_state=tenant_state,
            include_hidden=False,
            access_control_list=index_filters.access_control_list,
            cc_pair_access=_get_enforced_cc_pair_access(index_filters),
            restricted_cc_pair_guard=index_filters.cc_pair_access,
            source_types=index_filters.source_type or [],
            tags=index_filters.tags or [],
            document_sets=index_filters.document_set or [],
            project_id_filter=index_filters.project_id_filter,
            persona_id_filter=index_filters.persona_id_filter,
            created_at_range=index_filters.created_at_range,
            updated_at_range=index_filters.updated_at_range,
            min_chunk_index=None,
            max_chunk_index=None,
            attached_document_ids=index_filters.attached_document_ids,
            hierarchy_node_ids=index_filters.hierarchy_node_ids,
            forced_document_sets=index_filters.forced_document_set,
        )
        final_random_search_query = {
            "query": {
                "function_score": {
                    "query": {"bool": {"filter": search_filters}},
                    # See
                    # https://docs.opensearch.org/latest/query-dsl/compound/function-score/#the-random-score-function
                    "random_score": {
                        # We'll use a different seed per invocation.
                        "seed": random.randint(0, 1_000_000),
                        # Some field which has a unique value per document
                        # chunk.
                        "field": "_seq_no",
                    },
                    # Replaces whatever score was computed in the query.
                    "boost_mode": "replace",
                }
            },
            "size": num_to_retrieve,
            "timeout": f"{DEFAULT_OPENSEARCH_QUERY_TIMEOUT_S}s",
            # Exclude retrieving the vector fields in order to save on
            # retrieval cost as we don't need them upstream.
            "_source": {
                "excludes": [TITLE_VECTOR_FIELD_NAME, CONTENT_VECTOR_FIELD_NAME]
            },
        }
        if not OPENSEARCH_PROFILING_DISABLED:
            final_random_search_query["profile"] = True

        return final_random_search_query

    @staticmethod
    def _get_hybrid_search_subqueries(
        query_text: str,
        query_vector: list[float],
        vector_quantization: VectorQuantization,
        # The default number of neighbors to consider for knn vector similarity
        # search. This is higher than the number of results because the scoring
        # is hybrid. For a detailed breakdown, see where the default value is
        # set.
        vector_candidates: int = DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES,
    ) -> list[dict[str, Any]]:
        """Returns subqueries for hybrid search.

        Each of these subqueries are the "hybrid" component of this search. We
        search on various things and combine results.

        The return of this function is not sufficient to be directly supplied to
        the OpenSearch client. See get_hybrid_search_query.

        Normalization is not performed here.
        The weights of each of these subqueries should be configured in a search
        pipeline.

        The subqueries are a content vector similarity search and a combined
        title and content keyword search.

        NOTE: For OpenSearch, 5 is the maximum number of query clauses allowed
        in a single hybrid query. Source:
        https://docs.opensearch.org/latest/query-dsl/compound/hybrid/

        NOTE: Each query is independent during the search phase; there is no
        backfilling of scores for missing query components. What this means is
        that if a document was a good vector match but did not show up for
        keyword, it gets a score of 0 for the keyword component of the hybrid
        scoring. This is not as bad as just disregarding a score though as there
        is normalization applied after. So really it is "increasing" the missing
        score compared to if it was included and the range was renormalized.
        This does however mean that between docs that have high scores for say
        the vector field, the keyword scores between them are completely ignored
        unless they also showed up in the keyword query as a reasonably high
        match. TLDR, this is a bit of unique funky behavior but it seems ok.

        NOTE: Options considered and rejected:
        - minimum_should_match: Since it's hybrid search and users often provide
          semantic queries, there is often a lot of terms, and very low number
          of meaningful keywords (and a low ratio of keywords).
        - fuzziness AUTO: Typo tolerance (0/1/2 edit distance by term length).
          It's mostly for typos as the analyzer ("english" by default) already
          does some stemming and tokenization. In testing datasets, this makes
          recall slightly worse. It also is less performant so not really any
          reason to do it.

        Args:
            query_text: The text of the query to search for.
            query_vector: The vector embedding of the query to search for.
            vector_quantization: Quantization of the index vector fields.
            num_candidates: The number of candidates to consider for vector
                similarity search.
        """
        # Build sub-queries for hybrid search. Order must match normalization
        # pipeline weights.
        return [
            DocumentQuery._get_content_vector_similarity_search_query(
                query_vector, vector_quantization, vector_candidates
            ),
            DocumentQuery._get_title_content_combined_keyword_search_query(query_text),
        ]

    @staticmethod
    def _get_knn_field_query(
        query_vector: list[float],
        vector_quantization: VectorQuantization,
        vector_candidates: int,
    ) -> dict[str, Any]:
        """Returns the body of a knn query for one vector field."""
        knn_field_query: dict[str, Any] = {
            "vector": query_vector,
            "k": vector_candidates,
        }
        lucene_scalar_quantization = LUCENE_SCALAR_QUANTIZATION.get(vector_quantization)
        if lucene_scalar_quantization is not None:
            # Scores from quantized vectors are approximate. Rescore with the
            # full-precision vectors so the ranking and the hybrid
            # normalization use exact scores.
            knn_field_query["rescore"] = {
                "oversample_factor": lucene_scalar_quantization.rescore_oversample_factor
            }
        return knn_field_query

    @staticmethod
    def _get_content_vector_similarity_search_query(
        query_vector: list[float],
        vector_quantization: VectorQuantization,
        vector_candidates: int = DEFAULT_NUM_HYBRID_SUBQUERY_CANDIDATES,
        search_filters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        knn_field_query = DocumentQuery._get_knn_field_query(
            query_vector, vector_quantization, vector_candidates
        )
        if search_filters is not None:
            knn_field_query["filter"] = {"bool": {"filter": search_filters}}

        return {"knn": {CONTENT_VECTOR_FIELD_NAME: knn_field_query}}

    @staticmethod
    def _get_title_content_combined_keyword_search_query(
        query_text: str,
        search_filters: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        query = {
            "bool": {
                "should": [
                    {
                        "match": {
                            TITLE_FIELD_NAME: {
                                "query": query_text,
                                "operator": "or",
                                # The title fields are strongly discounted as
                                # they are included in the content. This just
                                # acts as a minor boost.
                                "boost": 0.1,
                            }
                        }
                    },
                    {
                        "match_phrase": {
                            TITLE_FIELD_NAME: {
                                "query": query_text,
                                "slop": 1,
                                "boost": 0.2,
                            }
                        }
                    },
                    {
                        # Analyzes the query and returns results which match any
                        # of the query's terms. More matches result in higher
                        # scores.
                        "match": {
                            CONTENT_FIELD_NAME: {
                                "query": query_text,
                                "operator": "or",
                                "boost": 1.0,
                            }
                        }
                    },
                    {
                        # Matches an exact phrase in a specified order.
                        "match_phrase": {
                            CONTENT_FIELD_NAME: {
                                "query": query_text,
                                # The number of words permitted between words of
                                # a query phrase and still result in a match.
                                "slop": 1,
                                "boost": 1.5,
                            }
                        }
                    },
                ],
                # Ensures at least one match subquery from the query is present
                # in the document. This defaults to 1, unless a filter or must
                # clause is supplied, in which case it defaults to 0.
                "minimum_should_match": 1,
            }
        }

        if search_filters is not None:
            query["bool"]["filter"] = search_filters

        return query

    @staticmethod
    def _get_search_filters(
        tenant_state: TenantState,
        include_hidden: bool,
        access_control_list: list[str] | None,
        cc_pair_access: CCPairAccessFilter | None,
        source_types: list[DocumentSource],
        tags: list[Tag],
        document_sets: list[str],
        project_id_filter: int | None,
        persona_id_filter: int | None,
        created_at_range: TimeRange | None,
        updated_at_range: TimeRange | None,
        min_chunk_index: int | None,
        max_chunk_index: int | None,
        max_chunk_size: int | None = None,
        document_id: str | None = None,
        # Assistant knowledge filters
        attached_document_ids: list[str] | None = None,
        hierarchy_node_ids: list[int] | None = None,
        # Operator-forced document-set scope (NAMES), applied as a standalone AND clause.
        forced_document_sets: list[str] | None = None,
        restricted_cc_pair_guard: CCPairAccessFilter | None = None,
    ) -> list[dict[str, Any]]:
        """Returns filters to be passed into the "filter" key of a search query.

        The "filter" key applies a logical AND operator to its elements, so
        every subfilter must evaluate to true in order for the document to be
        retrieved. This function returns a list of such subfilters.
        See https://docs.opensearch.org/latest/query-dsl/compound/bool/.

        TODO(ENG-3874): The terms queries returned by this function can be made
        more performant for large cardinality sets by sorting the values by
        their UTF-8 byte order.

        TODO(ENG-3875): This function can take even better advantage of filter
        caching by grouping "static" filters together into one sub-clause.

        Args:
            tenant_state: Tenant state containing the tenant ID.
            include_hidden: Whether to include hidden documents.
            access_control_list: Access control list for the documents to
                retrieve. If None, there is no restriction on the documents that
                can be retrieved. If not None, only public documents can be
                retrieved, or non-public documents where at least one acl
                provided here is present in the document's acl list.
            cc_pair_access: If not None (and access_control_list is not None),
                replaces the access control list filter above with the
                cc-pair access filter.
            restricted_cc_pair_guard: Read only when the access control list
                filter is used. Its hidden pairs are removed from that
                filter; see _get_restricted_cc_pair_guard.
            source_types: If supplied, only documents of one of these source
                types will be retrieved.
            tags: If supplied, only documents with an entry in their metadata
                list corresponding to a tag will be retrieved.
            document_sets: If supplied, only documents with at least one
                document set ID from this list will be retrieved.
            project_id_filter: If not None, only documents with this project ID
                in user projects will be retrieved. Additive — only applied
                when a knowledge scope already exists.
            persona_id_filter: If not None, only documents whose personas array
                contains this persona ID will be retrieved. Primary — creates
                a knowledge scope on its own.
            created_at_range: Inclusive window on the document's created_at.
            updated_at_range: Inclusive window on the document's last_updated.
                See document_index/FILTER_SEMANTICS.md ("Time filtering").
            min_chunk_index: The minimum chunk index to retrieve, inclusive. If
                None, no minimum chunk index will be applied.
            max_chunk_index: The maximum chunk index to retrieve, inclusive. If
                None, no maximum chunk index will be applied.
            max_chunk_size: The type of chunk to retrieve, specified by the
                maximum number of tokens it can hold. If None, no filter will be
                applied for this. Defaults to None.
                NOTE: See DocumentChunk.max_chunk_size.
            document_id: The document ID to retrieve. If None, no filter will be
                applied for this. Defaults to None.
            attached_document_ids: Document IDs explicitly attached to the
                assistant. If provided along with hierarchy_node_ids, documents
                matching EITHER criteria will be retrieved (OR logic).
            hierarchy_node_ids: Hierarchy node IDs (folders/spaces) attached to
                the assistant. Matches chunks where ancestor_hierarchy_node_ids
                contains any of these values.

        Raises:
            ValueError: document_id and attached_document_ids were supplied
                together. This is not allowed because they operate on the same
                schema field, and it does not semantically make sense to use
                them together.
            ValueError: Too many of one of the collection arguments was
                supplied.

        Returns:
            A list of filters to be passed into the "filter" key of a search
                query.
        """

        def _get_acl_visibility_filter(
            access_control_list: list[str],
        ) -> dict[str, dict[str, list[TermQuery[bool] | TermsQuery[str]] | int]]:
            """Returns a filter for the access control list.

            Since this returns an isolated bool should clause, it can be cached
            in OpenSearch independently of other clauses in _get_search_filters.

            Args:
                access_control_list: The access control list to restrict
                    documents to.

            Raises:
                ValueError: The number of access control list entries is greater
                    than MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.

            Returns:
                A filter for the access control list.
            """
            # Logical OR operator on its elements.
            acl_visibility_filter: dict[str, dict[str, Any]] = {
                "bool": {
                    "should": [{"term": {PUBLIC_FIELD_NAME: {"value": True}}}],
                    "minimum_should_match": 1,
                }
            }
            if access_control_list:
                if len(access_control_list) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                    raise ValueError(
                        f"Too many access control list entries: {len(access_control_list)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                    )
                # Use terms instead of a list of term within a should clause
                # because Lucene will optimize the filtering for large sets of
                # terms. Small sets of terms are not expected to perform any
                # differently than individual term clauses.
                acl_subclause: TermsQuery[str] = {
                    "terms": {ACCESS_CONTROL_LIST_FIELD_NAME: list(access_control_list)}
                }
                acl_visibility_filter["bool"]["should"].append(
                    acl_subclause  # ty: ignore[invalid-argument-type]
                )
            return acl_visibility_filter

        def _get_cc_pair_access_visibility_filter(
            cc_pair_access: CCPairAccessFilter,
            access_control_list: list[str],
        ) -> dict[str, Any]:
            """Returns the cc-pair access filter, a logical OR of:
            - the chunk is in an open cc-pair;
            - the chunk is in an ACL cc-pair, and is public or matches the
              user's ACL;
            - the chunk has no cc-pair (user files), and matches the access
              control list filter.

            Raises:
                ValueError: A term list is longer than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
            """
            for name, terms in (
                ("open cc-pair ids", cc_pair_access.open_cc_pair_ids),
                ("ACL cc-pair ids", cc_pair_access.acl_cc_pair_ids),
                ("user ACL entries", cc_pair_access.user_acl),
            ):
                if len(terms) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                    raise ValueError(
                        f"Too many {name}: {len(terms)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                    )

            # An empty terms list matches nothing, but leave empty clauses out.
            visibility_clauses: list[dict[str, Any]] = [
                {
                    "bool": {
                        "must_not": [{"exists": {"field": CC_PAIR_IDS_FIELD_NAME}}],
                        "filter": [_get_acl_visibility_filter(access_control_list)],
                    }
                }
            ]
            if cc_pair_access.open_cc_pair_ids:
                visibility_clauses.append(
                    {"terms": {CC_PAIR_IDS_FIELD_NAME: cc_pair_access.open_cc_pair_ids}}
                )
            if cc_pair_access.acl_cc_pair_ids:
                acl_match_clauses: list[dict[str, Any]] = [
                    {"term": {PUBLIC_FIELD_NAME: {"value": True}}}
                ]
                if cc_pair_access.user_acl:
                    acl_match_clauses.append(
                        {
                            "terms": {
                                ACCESS_CONTROL_LIST_FIELD_NAME: cc_pair_access.user_acl
                            }
                        }
                    )
                visibility_clauses.append(
                    {
                        "bool": {
                            "filter": [
                                {
                                    "terms": {
                                        CC_PAIR_IDS_FIELD_NAME: cc_pair_access.acl_cc_pair_ids
                                    }
                                },
                                {
                                    "bool": {
                                        "should": acl_match_clauses,
                                        "minimum_should_match": 1,
                                    }
                                },
                            ]
                        }
                    }
                )
            return {"bool": {"should": visibility_clauses, "minimum_should_match": 1}}

        def _get_restricted_cc_pair_guard(
            guard: CCPairAccessFilter,
        ) -> dict[str, Any]:
            """The access control list filter cannot require a data-access
            group, so it would show a SYNC_RESTRICTED pair's chunks to anyone
            matching the source ACL. It would also show the chunks of a pair
            awaiting its first permission sync, which can still be public.
            This clause hides chunks of the hidden pairs, unless an open or
            ACL pair of the chunk grants access.

            Raises:
                ValueError: A term list is longer than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
            """
            granting_cc_pair_ids = sorted(
                {*guard.open_cc_pair_ids, *guard.acl_cc_pair_ids}
            )
            for name, terms in (
                ("hidden restricted cc-pair ids", guard.hidden_restricted_cc_pair_ids),
                ("granting cc-pair ids", granting_cc_pair_ids),
            ):
                if len(terms) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                    raise ValueError(
                        f"Too many {name}: {len(terms)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                    )
            guard_clauses: list[dict[str, Any]] = [
                {
                    "bool": {
                        "must_not": [
                            {
                                "terms": {
                                    CC_PAIR_IDS_FIELD_NAME: guard.hidden_restricted_cc_pair_ids
                                }
                            }
                        ]
                    }
                }
            ]
            if granting_cc_pair_ids:
                guard_clauses.append(
                    {"terms": {CC_PAIR_IDS_FIELD_NAME: granting_cc_pair_ids}}
                )
            return {"bool": {"should": guard_clauses, "minimum_should_match": 1}}

        def _get_source_type_filter(
            source_types: list[DocumentSource],
        ) -> TermsQuery[str]:
            """Returns a filter for the source types.

            Since this returns an isolated terms clause, it can be cached in
            OpenSearch independently of other clauses in _get_search_filters.

            Args:
                source_types: The source types to restrict documents to.

            Raises:
                ValueError: The number of source types is greater than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
                ValueError: An empty list was supplied.

            Returns:
                A filter for the source types.
            """
            if not source_types:
                raise ValueError(
                    "source_types cannot be empty if trying to create a source type filter."
                )
            if len(source_types) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Too many source types: {len(source_types)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                )
            # Use terms instead of a list of term within a should clause because
            # Lucene will optimize the filtering for large sets of terms. Small
            # sets of terms are not expected to perform any differently than
            # individual term clauses.
            return {
                "terms": {
                    SOURCE_TYPE_FIELD_NAME: [
                        source_type.value for source_type in source_types
                    ]
                }
            }

        def _get_tag_filter(tags: list[Tag]) -> TermsQuery[str]:
            """Returns a filter for the tags.

            Since this returns an isolated terms clause, it can be cached in
            OpenSearch independently of other clauses in _get_search_filters.

            Args:
                tags: The tags to restrict documents to.

            Raises:
                ValueError: The number of tags is greater than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
                ValueError: An empty list was supplied.

            Returns:
                A filter for the tags.
            """
            if not tags:
                raise ValueError(
                    "tags cannot be empty if trying to create a tag filter."
                )
            if len(tags) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Too many tags: {len(tags)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                )
            # Kind of an abstraction leak, see
            # convert_metadata_dict_to_list_of_strings for why metadata list
            # entries are expected to look this way.
            tag_str_list = [
                f"{tag.tag_key}{INDEX_SEPARATOR}{tag.tag_value}" for tag in tags
            ]
            # Use terms instead of a list of term within a should clause because
            # Lucene will optimize the filtering for large sets of terms. Small
            # sets of terms are not expected to perform any differently than
            # individual term clauses.
            return {"terms": {METADATA_LIST_FIELD_NAME: tag_str_list}}

        def _get_document_set_filter(document_sets: list[str]) -> TermsQuery[str]:
            """Returns a filter for the document sets.

            Since this returns an isolated terms clause, it can be cached in
            OpenSearch independently of other clauses in _get_search_filters.

            Args:
                document_sets: The document sets to restrict documents to.

            Raises:
                ValueError: The number of document sets is greater than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
                ValueError: An empty list was supplied.

            Returns:
                A filter for the document sets.
            """
            if not document_sets:
                raise ValueError(
                    "document_sets cannot be empty if trying to create a document set filter."
                )
            if len(document_sets) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Too many document sets: {len(document_sets)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                )
            # Use terms instead of a list of term within a should clause because
            # Lucene will optimize the filtering for large sets of terms. Small
            # sets of terms are not expected to perform any differently than
            # individual term clauses.
            return {"terms": {DOCUMENT_SETS_FIELD_NAME: list(document_sets)}}

        def _get_user_project_filter(project_id: int) -> TermQuery[int]:
            return {"term": {USER_PROJECTS_FIELD_NAME: {"value": project_id}}}

        def _get_persona_filter(persona_id: int) -> TermQuery[int]:
            return {"term": {PERSONAS_FIELD_NAME: {"value": persona_id}}}

        def _get_date_range_clause(
            field_name: str,
            gte: datetime | None,
            lte: datetime | None,
            include_undated: bool,
        ) -> dict[str, Any]:
            """Inclusive [gte, lte] range clause on a date field; when
            include_undated is True, documents missing the field also match.
            Isolated bool clause, so OpenSearch can cache it independently."""
            # Convert to UTC if not already so the bounds are comparable to the
            # document data.
            range_bounds: dict[str, int] = {}
            if gte is not None:
                range_bounds["gte"] = int(datetime_to_utc(gte).timestamp())
            if lte is not None:
                range_bounds["lte"] = int(datetime_to_utc(lte).timestamp())

            # Logical OR operator on its elements.
            date_range_clause: dict[str, Any] = {
                "bool": {"should": [], "minimum_should_match": 1}
            }
            date_range_clause["bool"]["should"].append(
                {"range": {field_name: range_bounds}}
            )
            if include_undated:
                date_range_clause["bool"]["should"].append(
                    {"bool": {"must_not": {"exists": {"field": field_name}}}}
                )
            return date_range_clause

        def _get_document_time_filter(
            created_at_range: TimeRange | None,
            updated_at_range: TimeRange | None,
        ) -> list[dict[str, Any]]:
            """One null-tolerant clause per set range, to be AND-ed into the
            filter. created_at always keeps undated documents (over-extend);
            last_updated keeps them only for an old, open-ended lower bound, so
            recent-window queries aren't flooded by undated docs."""
            clauses: list[dict[str, Any]] = []
            if created_at_range is not None and created_at_range.has_bounds():
                clauses.append(
                    _get_date_range_clause(
                        CREATED_AT_FIELD_NAME,
                        gte=created_at_range.start,
                        lte=created_at_range.end,
                        include_undated=True,
                    )
                )
            if updated_at_range is not None and updated_at_range.has_bounds():
                include_undated = (
                    updated_at_range.start is not None
                    and updated_at_range.end is None
                    and updated_at_range.start
                    < datetime.now(timezone.utc)
                    - timedelta(days=ASSUMED_DOCUMENT_AGE_DAYS)
                )
                clauses.append(
                    _get_date_range_clause(
                        LAST_UPDATED_FIELD_NAME,
                        gte=updated_at_range.start,
                        lte=updated_at_range.end,
                        include_undated=include_undated,
                    )
                )
            return clauses

        def _get_chunk_index_filter(
            min_chunk_index: int | None, max_chunk_index: int | None
        ) -> dict[str, Any]:
            range_clause: dict[str, Any] = {"range": {CHUNK_INDEX_FIELD_NAME: {}}}
            if min_chunk_index is not None:
                range_clause["range"][CHUNK_INDEX_FIELD_NAME]["gte"] = min_chunk_index
            if max_chunk_index is not None:
                range_clause["range"][CHUNK_INDEX_FIELD_NAME]["lte"] = max_chunk_index
            return range_clause

        def _get_attached_document_id_filter(
            doc_ids: list[str],
        ) -> TermsQuery[str]:
            """
            Returns a filter for documents explicitly attached to an assistant.

            Since this returns an isolated terms clause, it can be cached in
            OpenSearch independently of other clauses in _get_search_filters.

            Args:
                doc_ids: The document IDs to restrict documents to.

            Raises:
                ValueError: The number of document IDs is greater than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
                ValueError: An empty list was supplied.

            Returns:
                A filter for the document IDs.
            """
            if not doc_ids:
                raise ValueError(
                    "doc_ids cannot be empty if trying to create a document ID filter."
                )
            if len(doc_ids) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Too many document IDs: {len(doc_ids)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                )
            # Use terms instead of a list of term within a should clause because
            # Lucene will optimize the filtering for large sets of terms. Small
            # sets of terms are not expected to perform any differently than
            # individual term clauses.
            return {"terms": {DOCUMENT_ID_FIELD_NAME: list(doc_ids)}}

        def _get_hierarchy_node_filter(
            node_ids: list[int],
        ) -> TermsQuery[int]:
            """
            Returns a filter for chunks whose ancestors include any of the given
            hierarchy nodes.

            Since this returns an isolated terms clause, it can be cached in
            OpenSearch independently of other clauses in _get_search_filters.

            Args:
                node_ids: The hierarchy node IDs to restrict documents to.

            Raises:
                ValueError: The number of hierarchy node IDs is greater than
                    MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY.
                ValueError: An empty list was supplied.

            Returns:
                A filter for the hierarchy node IDs.
            """
            if not node_ids:
                raise ValueError(
                    "node_ids cannot be empty if trying to create a hierarchy node ID filter."
                )
            if len(node_ids) > MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY:
                raise ValueError(
                    f"Too many hierarchy node IDs: {len(node_ids)}. Max allowed: {MAX_NUM_TERMS_ALLOWED_IN_TERMS_QUERY}."
                )
            # Use terms instead of a list of term within a should clause because
            # Lucene will optimize the filtering for large sets of terms. Small
            # sets of terms are not expected to perform any differently than
            # individual term clauses.
            return {"terms": {ANCESTOR_HIERARCHY_NODE_IDS_FIELD_NAME: list(node_ids)}}

        if document_id is not None and attached_document_ids is not None:
            raise ValueError(
                "document_id and attached_document_ids cannot be used together."
            )

        filter_clauses: list[dict[str, Any]] = []

        if not include_hidden:
            filter_clauses.append({"term": {HIDDEN_FIELD_NAME: {"value": False}}})

        if access_control_list is not None:
            # If an access control list is provided, the caller can only
            # retrieve public documents, and non-public documents where at least
            # one acl provided here is present in the document's acl list. If
            # there is explicitly no list provided, we make no restrictions on
            # the documents that can be retrieved.
            if cc_pair_access is not None:
                filter_clauses.append(
                    _get_cc_pair_access_visibility_filter(
                        cc_pair_access, access_control_list
                    )
                )
            else:
                filter_clauses.append(_get_acl_visibility_filter(access_control_list))
                if (
                    restricted_cc_pair_guard is not None
                    and restricted_cc_pair_guard.hidden_restricted_cc_pair_ids
                ):
                    filter_clauses.append(
                        _get_restricted_cc_pair_guard(restricted_cc_pair_guard)
                    )

        if forced_document_sets:
            # Its own top-level AND clause (not merged into the OR-based
            # knowledge_filter below), so it INTERSECTS rather than widens; placed
            # after the ACL clause so it never loosens permissions.
            filter_clauses.append(_get_document_set_filter(forced_document_sets))

        if source_types:
            # If at least one source type is provided, the caller will only
            # retrieve documents whose source type is present in this input
            # list.
            filter_clauses.append(_get_source_type_filter(source_types))

        if tags:
            # If at least one tag is provided, the caller will only retrieve
            # documents where at least one tag provided here is present in the
            # document's metadata list.
            filter_clauses.append(_get_tag_filter(tags))

        # Knowledge scope: explicit knowledge attachments restrict what an
        # assistant can see. When none are set the assistant searches
        # everything.
        #
        # persona_id_filter is a primary trigger — a persona with user files IS
        # explicit knowledge, so it can start a knowledge scope on its own.
        #
        # project_id_filter is a primary trigger — a chat inside a project is
        # scoped to that project, so project_id_filter restricts the search to
        # the project's files on its own (project chats do not search team
        # knowledge).
        has_knowledge_scope = (
            attached_document_ids
            or hierarchy_node_ids
            or document_sets
            or persona_id_filter is not None
            or project_id_filter is not None
        )

        if has_knowledge_scope:
            # Since this returns an isolated bool should clause, it can be
            # cached in OpenSearch independently of other clauses in
            # _get_search_filters.
            knowledge_filter: dict[str, Any] = {
                "bool": {"should": [], "minimum_should_match": 1}
            }
            if attached_document_ids:
                knowledge_filter["bool"]["should"].append(
                    _get_attached_document_id_filter(attached_document_ids)
                )
            if hierarchy_node_ids:
                knowledge_filter["bool"]["should"].append(
                    _get_hierarchy_node_filter(hierarchy_node_ids)
                )
            if document_sets:
                knowledge_filter["bool"]["should"].append(
                    _get_document_set_filter(document_sets)
                )
            if persona_id_filter is not None:
                knowledge_filter["bool"]["should"].append(
                    _get_persona_filter(persona_id_filter)
                )
            if project_id_filter is not None:
                knowledge_filter["bool"]["should"].append(
                    _get_user_project_filter(project_id_filter)
                )
            filter_clauses.append(knowledge_filter)

        if created_at_range is not None or updated_at_range is not None:
            filter_clauses.extend(
                _get_document_time_filter(created_at_range, updated_at_range)
            )

        if min_chunk_index is not None or max_chunk_index is not None:
            filter_clauses.append(
                _get_chunk_index_filter(min_chunk_index, max_chunk_index)
            )

        if document_id is not None:
            filter_clauses.append(
                {"term": {DOCUMENT_ID_FIELD_NAME: {"value": document_id}}}
            )

        if max_chunk_size is not None:
            filter_clauses.append(
                {"term": {MAX_CHUNK_SIZE_FIELD_NAME: {"value": max_chunk_size}}}
            )

        if tenant_state.multitenant:
            filter_clauses.append(
                {"term": {TENANT_ID_FIELD_NAME: {"value": tenant_state.tenant_id}}}
            )

        return filter_clauses

    @staticmethod
    def _get_match_highlights_configuration() -> dict[str, Any]:
        """
        Gets configuration for returning match highlights for a hit.
        """
        match_highlights_configuration: dict[str, Any] = {
            "fields": {
                CONTENT_FIELD_NAME: {
                    # See https://docs.opensearch.org/latest/search-plugins/searching-data/highlight/#highlighter-types
                    "type": "unified",
                    # The length in chars of a match snippet. Somewhat
                    # arbitrarily-chosen. fragment_size * number_of_fragments
                    # = 400 chars of highlights should be good enough.
                    "fragment_size": 100,
                    # The number of snippets to return per field per document
                    # hit.
                    "number_of_fragments": 4,
                    # These tags wrap matched keywords. Downstream code expects
                    # them.
                    "pre_tags": ["<hi>"],
                    "post_tags": ["</hi>"],
                }
            }
        }

        return match_highlights_configuration
