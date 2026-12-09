# # First, create the view definition
# def create_views(
#     db_session: Session,
#     tenant_id: str,
#     user_email: str,
#     allowed_docs_view_name: str,
#     kg_relationships_view_name: str,
#     kg_entity_view_name: str,
# ) -> None:


# def drop_views(
#     allowed_docs_view_name: str | None = None,
#     kg_relationships_view_name: str | None = None,
#     kg_entity_view_name: str | None = None,
# ) -> None:
#     """
#     Drops the temporary views created by create_views.
#     with get_session_with_current_tenant() as db_drop_session:
#         if kg_relationships_view_name:
#             revoke_kg_relationships = text(
#                 f"REVOKE SELECT ON {kg_relationships_view_name} FROM {DB_READONLY_USER}"
#             )
#             db_drop_session.execute(revoke_kg_relationships)
#             drop_kg_relationships = text(
#                 f"DROP VIEW IF EXISTS {kg_relationships_view_name}"
#             )
#             db_drop_session.execute(drop_kg_relationships)
#         if kg_entity_view_name:
#             revoke_kg_entities = text(
#                 f"REVOKE SELECT ON {kg_entity_view_name} FROM {DB_READONLY_USER}"
#             )
#             db_drop_session.execute(revoke_kg_entities)
#             drop_kg_entities = text(f"DROP VIEW IF EXISTS {kg_entity_view_name}")
#             db_drop_session.execute(drop_kg_entities)
#         if allowed_docs_view_name:
#             drop_allowed_docs = text(f"DROP VIEW IF EXISTS {allowed_docs_view_name}")
#             db_drop_session.execute(drop_allowed_docs)
