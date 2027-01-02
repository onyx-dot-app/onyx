from onyx.context.search.models import BaseFilters, PersonaSearchInfo
from onyx.context.search.pipeline import apply_search_start_floor
from onyx.db.postgres_tool_models import DocumentScope


def build_document_scope(
    persona_search: PersonaSearchInfo | None,
    user_selected_filters: BaseFilters | None,
    project_id_filter: int | None,
    persona_id_filter: int | None,
) -> DocumentScope:
    """The scope that SearchTool searches with (`_build_index_filters`), in the
    form the Postgres tool applies."""
    includes_user_files = project_id_filter is not None or persona_id_filter is not None
    if project_id_filter is not None and persona_id_filter is None:
        # Project-only search: only the project's files, and the request
        # filters do not apply.
        return DocumentScope(includes_user_files=True)

    filters = user_selected_filters or BaseFilters()
    document_set_names = persona_search.document_set_names if persona_search else []
    attached_document_ids = (
        persona_search.attached_document_ids if persona_search else []
    )
    hierarchy_node_ids = persona_search.hierarchy_node_ids if persona_search else []
    agent_has_knowledge = bool(
        document_set_names
        or attached_document_ids
        or hierarchy_node_ids
        or persona_id_filter is not None
    )
    requested_document_sets = filters.document_set or []
    required_document_set_names: list[str] = []
    if requested_document_sets and not agent_has_knowledge:
        document_set_names = requested_document_sets
    elif requested_document_sets:
        required_document_set_names = requested_document_sets
    return DocumentScope(
        document_set_names=document_set_names,
        required_document_set_names=required_document_set_names,
        attached_document_ids=attached_document_ids,
        hierarchy_node_ids=hierarchy_node_ids,
        includes_user_files=includes_user_files,
        source_types=filters.source_type,
        updated_at_range=apply_search_start_floor(
            filters.updated_at_range,
            persona_search.search_start_date if persona_search else None,
        ),
        created_at_range=filters.created_at_range,
        tags=filters.tags,
    )
