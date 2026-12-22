from sqlalchemy.orm import Session

from onyx.db.connector import check_connectors_exist
from onyx.db.document import check_docs_exist
from onyx.llm.model_capabilities import find_model_obj, get_model_map


def explicit_tool_calling_supported(model_provider: str, model_name: str) -> bool:
    model_map = get_model_map()
    model_obj = find_model_obj(
        model_map=model_map,
        provider=model_provider,
        model_name=model_name,
    )

    if not model_obj:
        return False
    return bool(model_obj.get("supports_function_calling"))


def is_document_search_available(db_session: Session) -> bool:
    docs_exist = check_docs_exist(db_session)
    connectors_exist = check_connectors_exist(db_session)
    return docs_exist or connectors_exist
