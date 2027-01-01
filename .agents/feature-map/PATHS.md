# Path → Component Lookup

The only record of which component owns which code. Rules for this file are in
[README.md](README.md#components).

```bash
git diff --name-only <base>...HEAD
```

Match each changed path against the tables below. The longest matching path
wins. Then read the component documents it names, in
[components/](components/) or [components/connectors/](components/connectors/).
A row that names two components means both own rules in that code: read both.
A path that only a broad row or `## Not mapped` covers is not low risk: read
the nearest code and its tests.

Each path is a repo-root path. A `*` matches any characters, so a glob row
covers new files that match it.

---

## Backend: core loop

| Path | Component(s) |
|---|---|
| `backend/onyx/chat/execution.py`, `backend/onyx/chat/agent.py`, `backend/onyx/chat/errors.py` | core-chat-loop |
| `backend/onyx/chat/renderer.py`, `backend/onyx/chat/presentation.py` | streaming-protocol, core-chat-loop, code-execution |
| `backend/onyx/chat/persistence.py` | chat-persistence, core-chat-loop |
| `backend/onyx/chat/history_store.py`, `backend/onyx/chat/response.py`, `backend/onyx/db/chat_checkpoint.py` | chat-persistence |
| `backend/onyx/chat/run_store.py`, `backend/onyx/chat/checkpoint.py`, `backend/onyx/chat/restoration.py` | agent-runtime, chat-persistence |
| `backend/onyx/chat/delegation.py` | agent-runtime, agents-personas |
| `backend/onyx/tools/tool_implementations/subagents/` | core-chat-loop, tools-framework |
| `backend/onyx/tools/tool_implementations/skills/` | skills, tools-framework |
| `backend/onyx/chat/files.py` | context-assembly, projects |
| `backend/onyx/chat/file_preview.py` | file-store-and-user-files, code-execution |
| `backend/onyx/db/hosted_page.py`, `backend/ee/onyx/db/hosted_page.py`, `backend/onyx/db/hosted_page_data.py`, `backend/onyx/db/hosted_page_request.py`, `backend/onyx/background/celery/tasks/hosted_pages/` | hosted-pages |
| `backend/onyx/integrations/page_requests.py` | hosted-pages, mcp-and-custom-tools |
| `backend/onyx/chat/README.md` | core-chat-loop, context-assembly |
| `backend/onyx/chat/models.py` | core-chat-loop, streaming-protocol |
| `backend/onyx/chat/mention_models.py` | skills, streaming-protocol, chat-persistence |
| `backend/onyx/chat/COMPRESSION.md`, `backend/onyx/chat/prompt_utils.py`, `backend/onyx/chat/prompt_formatting.py`, `backend/onyx/chat/tool_images.py`, `backend/onyx/llm/token_budget.py` | context-assembly |
| `backend/onyx/chat/chat_utils.py` | context-assembly, chat-persistence |
| `backend/onyx/chat/cache_expiry.py`, `backend/onyx/background/celery/tasks/chat_compaction/` | context-assembly, background-jobs |
| `backend/onyx/background/celery/tasks/memory_dreaming/`, `backend/onyx/secondary_llm_flows/memory_dreaming.py`, `backend/onyx/secondary_llm_flows/models.py`, `backend/onyx/prompts/memory_dreaming.py` | chat-preferences, background-jobs |
| `backend/onyx/chat/process_message.py`, `backend/onyx/chat/chat_processing_checker.py`, `backend/onyx/chat/stop_signal_checker.py` | core-chat-loop |
| `backend/onyx/chat/research_models.py` | chat-persistence, streaming-protocol |
| `backend/onyx/chat/emitter.py`, `backend/onyx/chat/stream_buffer.py`, `backend/onyx/chat/agent_stream.py` | core-chat-loop, streaming-protocol |
| `backend/onyx/chat/incognito.py`, `backend/onyx/db/incognito.py` | chat-persistence |
| `backend/onyx/chat/incognito_context.py` | chat-persistence, context-assembly |
| `backend/onyx/prompts/`, `backend/ee/onyx/prompts/` | context-assembly |
| `backend/onyx/chat/citation_processor.py`, `backend/onyx/chat/citation_utils.py` | citations |
| `backend/onyx/chat/tool_approvals.py`, `backend/onyx/chat/auto_approval.py`, `backend/onyx/prompts/auto_approval.py`, `backend/onyx/db/approval_request.py` | mcp-and-custom-tools |
| `backend/onyx/chat/argument_headers.py` | mcp-and-custom-tools |
| `backend/onyx/chat/tool_questions.py`, `backend/onyx/db/question_request.py` | mcp-and-custom-tools, tools-framework |
| `backend/onyx/db/chat_response.py`, `backend/onyx/db/chat_subagents.py`, `backend/onyx/db/chat_inputs.py` | chat-persistence |
| `backend/onyx/db/chat.py`, `backend/onyx/db/chat_search.py`, `backend/onyx/db/feedback.py` | chat-persistence |
| `backend/ee/onyx/background/celery/tasks/ttl_management/` | chat-persistence, background-jobs |
| `backend/onyx/server/query_and_chat/chat_backend.py`, `backend/onyx/server/query_and_chat/models.py`, `backend/onyx/server/query_and_chat/session_loading.py`, `backend/onyx/server/query_and_chat/chat_utils.py` | core-chat-loop, chat-persistence |
| `backend/onyx/server/query_and_chat/streaming_models.py`, `backend/onyx/server/query_and_chat/placement.py`, `backend/onyx/server/query_and_chat/acp_stream.py` | streaming-protocol |
| `backend/onyx/server/query_and_chat/token_limit.py` | rate-and-usage-limits |
| `backend/onyx/server/query_and_chat/chat_browser.py` | craft-sandboxes, code-execution |
| `backend/onyx/server/query_and_chat/command_approvals.py` | sandbox-egress-proxy |
| `backend/onyx/server/query_and_chat/chrome_browser.py`, `backend/onyx/browser_extension/` | code-execution, desktop-widget-extensions |
| `backend/onyx/secondary_llm_flows/chat_session_naming.py` | chat-persistence |
| `backend/onyx/chat/session_naming.py` | chat-persistence, core-chat-loop |

## Backend: tools

| Path | Component(s) |
|---|---|
| `backend/onyx/tools/` | tools-framework |
| `backend/onyx/tools/tool_implementations/search/` | internal-search |
| `backend/onyx/tools/tool_implementations/postgres/`, `backend/onyx/db/postgres_tool.py` | internal-search |
| `backend/onyx/tools/tool_implementations/web_search/`, `backend/onyx/tools/tool_implementations/open_url/` | web-search |
| `backend/onyx/tools/tool_implementations/images/` | image-generation |
| `backend/onyx/tools/tool_implementations/code_mode/` | code-execution |
| `backend/onyx/tools/tool_implementations/sandbox/`, `backend/onyx/prompts/sandbox_tools.py`, `backend/onyx/prompts/browser_tools.py` | code-execution |
| `backend/onyx/tools/tool_implementations/sandbox/page_tools.py`, `backend/onyx/tools/tool_implementations/sandbox/page_data_tools.py` | hosted-pages, code-execution |
| `backend/onyx/tools/tool_implementations/mcp/`, `backend/onyx/tools/tool_implementations/api_app/` | mcp-and-custom-tools |
| `backend/onyx/tools/tool_implementations/memory/`, `backend/onyx/db/memory.py`, `backend/onyx/context/models.py` | chat-preferences |
| `backend/onyx/tools/tool_implementations/file_reader/` | file-store-and-user-files |
| `backend/onyx/tools/tool_implementations/list_files/` | context-assembly, file-store-and-user-files |
| `backend/onyx/tools/file_snapshot.py` | file-store-and-user-files, chat-persistence |

## Backend: search and index

| Path | Component(s) |
|---|---|
| `backend/onyx/context/` | internal-search |
| `backend/onyx/context/search/federated/` | federated-search |
| `backend/onyx/context/search/preprocessing/access_filters.py` | access-control |
| `backend/onyx/secondary_llm_flows/`, `backend/ee/onyx/secondary_llm_flows/`, `backend/ee/onyx/db/search.py` | internal-search |
| `backend/onyx/server/features/search/`, `backend/onyx/server/query_and_chat/query_backend.py`, `backend/ee/onyx/server/query_and_chat/`, `backend/ee/onyx/search/` | internal-search |
| `web/src/ee/sections/SearchUI.tsx`, `web/src/ee/sections/SearchCard.tsx`, `web/src/ee/lib/search/`, `web/src/ee/providers/QueryControllerProvider.tsx`, `web/src/providers/QueryControllerProvider.tsx` | internal-search |
| `backend/onyx/document_index/` | document-index |
| `backend/ee/onyx/server/service_status/`, `web/src/lib/service-status/`, `web/src/views/admin/ServiceStatusPage/`, `web/src/app/ee/admin/service-status/` | document-index, background-jobs |
| `backend/onyx/natural_language_processing/` | document-index, internal-search |
| `backend/onyx/db/search_settings.py`, `backend/onyx/db/swap_index.py`, `backend/onyx/db/port_attempt.py`, `backend/onyx/db/port_orphan_candidate.py` | document-index |
| `backend/onyx/redis/redis_document_set.py`, `backend/onyx/redis/redis_usergroup.py`, `backend/ee/onyx/background/celery/tasks/vespa/` | document-index |
| `backend/onyx/server/manage/search_settings.py`, `backend/onyx/server/manage/embedding/` | document-index |
| `backend/onyx/background/celery/tasks/vespa/`, `backend/onyx/background/celery/tasks/port/`, `backend/onyx/background/celery/tasks/index_reclaim/`, `backend/onyx/background/celery/tasks/cc_pair_ids_backfill/` | document-index |
| `backend/model_server/`, `backend/shared_configs/embedding_models.py` | document-index |
| `backend/onyx/access/`, `backend/ee/onyx/access/`, `backend/onyx/db/document_access.py`, `backend/onyx/db/access.py` | access-control |
| `backend/onyx/db/document_set.py`, `backend/onyx/db/user_group.py`, `backend/onyx/server/features/document_set/`, `backend/ee/onyx/db/document_set.py` | access-control |
| `backend/ee/onyx/server/user_group/`, `backend/ee/onyx/db/user_group.py` | access-control, authorization |
| `terraform-provider-onyx/internal/provider/user_group_resource.go`, `terraform-provider-onyx/docs/resources/user_group.md`, `terraform-provider-onyx/examples/resources/onyx_user_group/`, `terraform-provider-onyx/README.md` | authorization |
| `backend/ee/onyx/external_permissions/`, `backend/onyx/db/permission_sync_attempt.py` | permission-sync |
| `backend/ee/onyx/external_permissions/post_query_censoring.py` | access-control |
| `backend/ee/onyx/background/celery/tasks/doc_permission_syncing/`, `backend/ee/onyx/background/celery/tasks/external_group_syncing/`, `backend/ee/onyx/db/external_perm.py`, `backend/ee/onyx/db/document.py` | permission-sync |
| `backend/onyx/utils/lease_heartbeat.py` | permission-sync, indexing-pipeline |
| `backend/onyx/federated_connectors/`, `backend/onyx/db/federated.py`, `backend/onyx/server/federated/` | federated-search |
| `backend/onyx/server/features/web_search/`, `backend/onyx/server/manage/web_search/`, `backend/onyx/db/web_search.py` | web-search |

## Backend: ingestion

| Path | Component(s) |
|---|---|
| `backend/onyx/connectors/` | connectors |
| `backend/onyx/webhook_server/`, `backend/onyx/webhook_server_main.py`, `deployment/helm/charts/onyx/templates/webhook-server-deployment.yaml`, `deployment/helm/charts/onyx/templates/webhook-server-service.yaml`, `deployment/helm/charts/onyx/templates/webhook-server-servicemonitor.yaml`, `deployment/helm/charts/onyx/templates/ingress-webhook.yaml` | connectors |
| `backend/onyx/db/connector_event_inbox.py` | connectors |
| `backend/onyx/connectors/capability_checks/`, `backend/ee/onyx/connectors/`, `backend/onyx/background/celery/tasks/capability_checks/`, `backend/onyx/server/documents/capability_check_runs.py`, `backend/onyx/server/documents/credential_capabilities.py` | connector-capability-checks |
| `backend/onyx/connectors/*/capability_checks.py`, `backend/ee/onyx/external_permissions/*/capability_checks.py` | connector-capability-checks |
| `backend/onyx/connectors/pairing_access.py` | access-control, cc-pairs-and-creds |
| `backend/onyx/server/documents/connector_edit.py`, `backend/onyx/server/documents/connector_edit_models.py`, `backend/onyx/db/connector_edit_requests.py`, `backend/onyx/db/backfill_models.py`, `backend/onyx/db/new_parent_backfill.py` | connectors |
| `backend/onyx/connectors/confluence/` | confluence |
| `backend/onyx/connectors/slack/` | slack |
| `backend/onyx/connectors/google_drive/`, `backend/onyx/connectors/google_utils/` | google-drive |
| `backend/onyx/connectors/microsoft_utils/`, `backend/onyx/connectors/sharepoint/`, `backend/onyx/connectors/onedrive/` | microsoft-graph |
| `backend/onyx/connectors/outlook/` | outlook |
| `backend/onyx/connectors/teams/` | teams |
| `backend/onyx/connectors/smb/` | smb |
| `backend/onyx/indexing/` | indexing-pipeline |
| `backend/onyx/indexing/adapters/user_file_indexing_adapter.py` | file-store-and-user-files, indexing-pipeline |
| `backend/onyx/indexing/adapters/chat_artifact_indexing_adapter.py`, `backend/onyx/indexing/chat_artifact_index.py` | file-store-and-user-files, indexing-pipeline |
| `backend/onyx/background/indexing/`, `backend/onyx/db/index_attempt*.py`, `backend/onyx/db/indexing_coordination.py` | indexing-pipeline |
| `backend/onyx/background/celery/tasks/docfetching/`, `backend/onyx/background/celery/tasks/docprocessing/`, `backend/onyx/background/celery/tasks/docconversion/`, `backend/onyx/background/celery/tasks/tabular_rechunk/` | indexing-pipeline |
| `backend/onyx/file_store/document_batch_storage.py`, `backend/onyx/db/targeted_reindex.py`, `backend/onyx/redis/redis_docprocessing.py` | indexing-pipeline |
| `backend/onyx/db/connector.py`, `backend/onyx/db/credentials.py`, `backend/onyx/db/connector_credential_pair.py`, `backend/onyx/db/credential_capability.py`, `backend/ee/onyx/db/credentials.py` | cc-pairs-and-creds |
| `backend/onyx/db/cc_pair_runs.py`, `backend/onyx/db/cc_pair_runs_models.py`, `backend/onyx/db/cc_pair_run_resolution.py`, `backend/onyx/db/deletion_attempt.py` | cc-pairs-and-creds |
| `backend/onyx/utils/encryption.py`, `backend/onyx/utils/sensitive.py`, `backend/ee/onyx/utils/encryption.py`, `backend/ee/onyx/db/rotate_encryption_key.py`, `backend/scripts/reencrypt_secrets.py`, `backend/scripts/decrypt.py` | cc-pairs-and-creds |
| `backend/onyx/server/manage/administrative.py` | cc-pairs-and-creds, indexing-pipeline |
| `backend/ee/onyx/server/oauth/` | cc-pairs-and-creds |
| `backend/ee/onyx/server/documents/`, `backend/ee/onyx/db/connector_credential_pair.py` | cc-pairs-and-creds, permission-sync |
| `backend/onyx/connectors/personal_index/`, `backend/ee/onyx/personal_index/`, `backend/ee/onyx/server/personal_index/`, `backend/onyx/db/personal_index*.py`, `backend/ee/onyx/db/personal_index_*.py` | cc-pairs-and-creds, access-control |
| `backend/ee/onyx/db/cc_pair_data_access.py`, `backend/ee/onyx/db/connector_manage_access.py` | cc-pairs-and-creds, access-control |
| `backend/onyx/db/document.py`, `backend/onyx/db/chunk.py`, `backend/onyx/db/tag.py` | indexing-pipeline, document-index |
| `backend/onyx/file_processing/`, `backend/onyx/file_store/`, `backend/onyx/db/file_record.py`, `backend/onyx/db/file_content.py`, `backend/onyx/db/user_file.py` | file-store-and-user-files |
| `backend/onyx/background/celery/tasks/user_file_processing/`, `backend/onyx/background/celery/tasks/chat_artifact_indexing/` | file-store-and-user-files |
| `backend/onyx/server/documents/` | cc-pairs-and-creds, indexing-pipeline |

## Backend: configuration surfaces

| Path | Component(s) |
|---|---|
| `backend/onyx/db/persona.py`, `backend/onyx/db/persona_sharing.py`, `backend/onyx/db/pinned_personas.py`, `backend/onyx/db/persona_access.py`, `backend/onyx/server/features/persona/`, `backend/onyx/server/features/default_assistant/`, `backend/ee/onyx/db/persona.py` | agents-personas |
| `backend/onyx/db/projects.py`, `backend/onyx/server/features/projects/` | projects |
| `backend/onyx/skills/`, `backend/onyx/db/skill.py`, `backend/onyx/db/skill_models.py`, `backend/onyx/db/plugin.py`, `backend/onyx/db/plugin_access.py`, `backend/onyx/db/skill_limit.py`, `backend/onyx/db/marketplace.py`, `backend/onyx/integrations/github_auth.py`, `backend/onyx/background/celery/tasks/marketplace_sync/`, `backend/onyx/server/features/skill/` | skills |
| `backend/onyx/server/features/action_policies/` | sandbox-egress-proxy, plugins |
| `backend/onyx/db/mcp.py`, `backend/onyx/server/features/mcp/`, `backend/onyx/server/features/tool/`, `backend/onyx/db/tools.py` | mcp-and-custom-tools |
| `backend/onyx/server/features/tool/tool_visibility.py` | mcp-and-custom-tools, plugins |
| `backend/onyx/integrations/`, `backend/onyx/db/integration.py`, `backend/onyx/db/integration_access.py`, `backend/onyx/db/integration_connection.py`, `backend/onyx/db/integration_policy.py`, `backend/onyx/server/features/integrations/` | mcp-and-custom-tools, sandbox-egress-proxy |
| `terraform-provider-onyx/internal/client/custom_tool.go`, `terraform-provider-onyx/internal/client/custom_tool_test.go`, `terraform-provider-onyx/internal/provider/custom_tool_resource.go`, `terraform-provider-onyx/internal/provider/custom_tool_resource_test.go`, `terraform-provider-onyx/internal/provider/custom_tool_availability_test.go`, `terraform-provider-onyx/docs/resources/custom_tool.md` | mcp-and-custom-tools |
| `terraform-provider-onyx/internal/client/agent.go`, `terraform-provider-onyx/internal/client/agent_test.go`, `terraform-provider-onyx/internal/provider/agent_resource.go`, `terraform-provider-onyx/internal/provider/agent_resource_test.go`, `terraform-provider-onyx/internal/provider/agent_listed_test.go`, `terraform-provider-onyx/internal/provider/agent_label_resource.go`, `terraform-provider-onyx/internal/provider/agent_label_resource_test.go`, `terraform-provider-onyx/docs/resources/agent.md`, `terraform-provider-onyx/examples/resources/onyx_agent/` | agents-personas |
| `backend/onyx/db/user_preferences.py` | chat-preferences |
| `backend/onyx/server/settings/api.py`, `backend/onyx/server/settings/models.py`, `backend/onyx/server/settings/store.py`, `backend/onyx/server/settings/build_info.py` | chat-preferences |
| `backend/onyx/db/hierarchy.py`, `backend/onyx/server/features/hierarchy/`, `backend/ee/onyx/db/hierarchy.py` | agents-personas, access-control |

## Backend: platform

| Path | Component(s) |
|---|---|
| `backend/onyx/auth/`, `backend/ee/onyx/auth/`, `backend/onyx/server/auth/`, `backend/onyx/server/saml*.py`, `backend/onyx/server/oidc_multi.py`, `backend/onyx/server/sso_discovery.py`, `backend/onyx/server/manage/sso/`, `backend/onyx/server/manage/oauth_test.py` | auth-and-identity |
| `backend/onyx/server/auth/mobile.py`, `backend/onyx/auth/mobile_sso/` | mobile-app, auth-and-identity |
| `backend/ee/onyx/server/scim/`, `backend/ee/onyx/db/saml.py`, `backend/ee/onyx/db/scim.py`, `backend/ee/onyx/db/tenant_sso_domain.py`, `backend/ee/onyx/background/celery/tasks/sso_domain_revalidation/` | auth-and-identity |
| `backend/onyx/db/users.py`, `backend/onyx/db/auth.py`, `backend/onyx/db/api_key.py`, `backend/onyx/db/api_key_email.py`, `backend/onyx/db/pat.py`, `backend/onyx/db/saml.py`, `backend/onyx/db/sso_provider.py`, `backend/onyx/server/api_key/`, `backend/onyx/server/pat/`, `backend/onyx/server/manage/users.py`, `backend/onyx/server/manage/profile_image.py` | auth-and-identity |
| `backend/onyx/oauth/` | auth-and-identity |
| `backend/onyx/oauth_provider/`, `backend/onyx/db/oauth_provider.py`, `backend/onyx/server/oauth_provider/` | auth-and-identity |
| `backend/onyx/server/security/`, `backend/onyx/db/security_settings.py`, `backend/onyx/server/features/password/` | auth-and-identity |
| `backend/onyx/utils/url.py`, `backend/onyx/utils/url_httpx2.py`, `backend/onyx/utils/playwright_fetch.py` | auth-and-identity |
| `backend/onyx/auth/permissions.py`, `backend/onyx/auth/scoped_permissions.py`, `backend/onyx/auth/permission_projection.py` | authorization |
| `backend/onyx/db/permissions.py`, `backend/onyx/db/scoped_permissions.py` | authorization |
| `backend/onyx/server/auth_check.py`, `backend/ee/onyx/server/auth_check.py` | authorization |
| `backend/onyx/server/pat/models.py` | authorization |
| `backend/onyx/db/tenant_shard.py`, `backend/onyx/db/engine/` | multi-tenancy |
| `backend/ee/onyx/server/tenants/`, `backend/ee/onyx/db/user_tenant_mapping.py`, `backend/ee/onyx/db/tenant_snapshot.py`, `backend/ee/onyx/db/tenant_provisioning.py`, `backend/ee/onyx/db/tenant_catalog.py`, `backend/ee/onyx/background/celery/tasks/tenant_provisioning/`, `backend/ee/onyx/background/celery/tasks/tenant_delete/`, `backend/ee/onyx/db/tenant_decommission.py`, `backend/ee/onyx/background/celery/tasks/tenant_decommission/`, `backend/ee/onyx/server/metrics/tenant_decommission_metrics.py`, `backend/scripts/tenant_cleanup/` | multi-tenancy |
| `backend/shared_configs/contextvars.py`, `backend/alembic/run_multitenant_migrations.py`, `backend/alembic/env.py`, `backend/alembic_tenants/`, `backend/onyx/redis/tenant_redis_client.py`, `backend/onyx/redis/redis_pool.py` | multi-tenancy |
| `backend/onyx/utils/threadpool_concurrency.py`, `backend/onyx/utils/middleware.py` | multi-tenancy |
| `backend/onyx/server/features/playground_onboarding/`, `backend/onyx/db/playground_checklist.py` | multi-tenancy |
| `backend/onyx/server/features/playground_trial/` | multi-tenancy |
| `backend/ee/onyx/server/middleware/tenant_tracking.py` | multi-tenancy, billing |
| `backend/onyx/server/middleware/rate_limiting.py` | rate-and-usage-limits |
| `backend/onyx/server/middleware/latency_logging.py` | observability |
| `backend/onyx/background/celery/`, `backend/onyx/background/periodic_poller.py`, `backend/onyx/background/task_utils.py`, `backend/onyx/background/README.md`, `backend/ee/onyx/background/`, `backend/onyx/db/tasks.py`, `backend/onyx/db/sync_record.py`, `backend/onyx/db/background_error.py` | background-jobs |
| `backend/onyx/redis/redis_connector_prune.py`, `backend/onyx/redis/redis_connector_delete.py`, `backend/onyx/redis/redis_connector_stop.py` | background-jobs |
| `backend/onyx/feature_flags/`, `backend/ee/onyx/feature_flags/`, `backend/onyx/utils/variable_functionality.py`, `backend/scripts/make_foss_repo.sh` | editions-and-gating |
| `backend/ee/onyx/server/middleware/tier_gate.py`, `backend/ee/onyx/configs/license_enforcement_config.py`, `backend/onyx/server/settings/tier_order.py`, `web/src/lib/tiers/` | editions-and-gating |
| `web/src/lib/badges/` | editions-and-gating |
| `backend/onyx/configs/llm_configs.py`, `backend/onyx/configs/model_configs.py` | llm-providers |
| `backend/onyx/configs/onyxbot_configs.py` | slack-bot |
| `backend/onyx/configs/sandbox_configs.py` | craft-sandboxes |
| `backend/onyx/tracing/`, `backend/ee/onyx/tracing/`, `backend/onyx/server/manage/tracing/`, `backend/onyx/db/tracing.py`, `backend/onyx/server/metrics/` | observability |
| `backend/onyx/server/metrics/mcp_server.py` | mcp-server, observability |
| `backend/onyx/server/metrics/sandbox_node_demand_metrics.py` | craft-sandboxes, observability |
| `backend/onyx/server/metrics/mcp_client.py` | mcp-and-custom-tools, observability |
| `backend/onyx/db/llm_usage.py`, `backend/onyx/db/usage.py`, `backend/onyx/db/user_usage.py`, `backend/onyx/db/system_usage.py`, `backend/onyx/server/features/usage/` | observability |
| `backend/ee/onyx/server/analytics/`, `backend/ee/onyx/db/analytics.py`, `backend/ee/onyx/db/usage_export.py` | observability |
| `backend/onyx/utils/audit.py`, `backend/onyx/utils/credential_audit.py`, `backend/ee/onyx/utils/audit.py`, `backend/ee/onyx/utils/credential_audit.py`, `backend/ee/onyx/utils/audit_stats.py`, `backend/ee/onyx/server/security/`, `web/src/views/admin/AuditLogsSection.tsx`, `backend/ee/onyx/server/query_history/`, `backend/ee/onyx/db/query_history.py`, `backend/ee/onyx/server/reporting/`, `backend/ee/onyx/background/celery/tasks/usage_reporting/` | observability |
| `backend/onyx/db/cost_override.py`, `backend/onyx/llm/cost_overrides.py` | observability, llm-providers |
| `backend/onyx/utils/telemetry.py`, `backend/onyx/utils/timing.py`, `backend/ee/onyx/utils/telemetry.py`, `backend/ee/onyx/utils/posthog_client.py` | observability |
| `backend/onyx/utils/fleet_telemetry.py`, `backend/onyx/utils/fleet_query_telemetry.py`, `backend/onyx/utils/fleet_telemetry_collector.py`, `backend/onyx/utils/fleet_telemetry_resources.py`, `backend/onyx/db/fleet_enrollment.py`, `backend/onyx/db/fleet_telemetry.py`, `deployment/fleet-telemetry.md` | fleet-telemetry |
| `backend/ee/onyx/server/log_export/`, `backend/ee/onyx/background/celery/tasks/log_export/`, `deployment/helm/charts/onyx/templates/log-export-rbac.yaml`, `deployment/helm/charts/onyx/dashboards/` | observability |
| `backend/onyx/hooks/`, `backend/ee/onyx/hooks/`, `backend/onyx/db/hook.py`, `backend/onyx/server/features/hooks/`, `backend/ee/onyx/server/features/hooks/`, `backend/onyx/utils/external_endpoint.py` | hooks |
| `backend/onyx/db/token_limit.py`, `backend/onyx/server/usage_limits.py`, `backend/onyx/server/playground_caps.py`, `backend/onyx/server/tenant_usage_limits.py`, `backend/onyx/server/manage/invite_rate_limit.py`, `backend/onyx/db/tenant_invite_counter.py` | rate-and-usage-limits |
| `backend/onyx/server/api_key_usage.py`, `backend/ee/onyx/server/usage_limits.py`, `backend/ee/onyx/server/tenant_usage_limits.py`, `backend/ee/onyx/server/spending_limits/`, `backend/ee/onyx/db/token_limit.py`, `backend/ee/onyx/server/query_and_chat/token_limit.py` | rate-and-usage-limits |
| `backend/ee/onyx/server/billing/`, `backend/ee/onyx/server/license/`, `backend/ee/onyx/server/metrics/`, `backend/scripts/seed_dev_license.py` | billing |
| `backend/ee/onyx/server/middleware/license_enforcement.py`, `backend/ee/onyx/db/license.py`, `backend/ee/onyx/utils/license.py`, `backend/ee/onyx/utils/license_expiry.py`, `backend/ee/onyx/background/celery/tasks/license_reclaim/` | billing |
| `backend/ee/onyx/server/tenants/proxy.py`, `backend/ee/onyx/server/tenants/product_gating.py`, `backend/ee/onyx/configs/multi_tenant_gating_config.py` | billing, multi-tenancy |
| `backend/ee/onyx/server/tenants/billing.py`, `backend/ee/onyx/server/tenants/billing_api.py`, `backend/ee/onyx/server/tenants/control_plane_api.py`, `backend/ee/onyx/server/tenants/tier_management.py` | billing |
| `backend/ee/onyx/utils/tier.py`, `backend/ee/onyx/server/settings/` | billing, editions-and-gating |
| `backend/ee/onyx/db/community_downgrade.py` | billing |
| `backend/ee/onyx/server/enterprise_settings/` | whitelabelling-and-theme |
| `backend/ee/onyx/db/standard_answer.py`, `backend/ee/onyx/server/manage/standard_answer.py`, `backend/ee/onyx/onyxbot/slack/handlers/handle_standard_answers.py`, `backend/ee/onyx/server/query_and_chat/query_backend.py` | standard-answers |
| `backend/onyx/db/notification.py`, `backend/onyx/db/release_notes.py`, `backend/onyx/db/admin_banner.py`, `backend/onyx/server/features/notifications/`, `backend/onyx/server/features/release_notes/`, `backend/onyx/server/features/admin_banner/`, `backend/onyx/db/connector_alerts.py` | notifications |
| `backend/ee/onyx/utils/license_notifications.py` | notifications |
| `backend/ee/onyx/utils/opensearch_notifications.py` | notifications, document-index |
| `backend/ee/onyx/background/celery/tasks/license_notifications/` | notifications, billing |

## Backend: integrations

| Path | Component(s) |
|---|---|
| `backend/onyx/onyxbot/`, `backend/ee/onyx/onyxbot/`, `backend/onyx/db/slack_bot.py`, `backend/onyx/db/slack_channel_config.py`, `backend/onyx/server/manage/slack_bot.py`, `backend/onyx/server/manage/validate_tokens.py` | slack-bot |
| `backend/onyx/onyxbot/discord/`, `backend/onyx/db/discord_bot.py`, `backend/onyx/server/manage/discord_bot/` | discord-bot |
| `backend/onyx/server/onyx_api/` | onyx-api |
| `tools/ods/internal/openapi/`, `tools/ods/internal/docs/openapi.go`, `backend/scripts/api_inference_sample.py`, `web/tools/openapi-types/`, `web/lib/shared/src/api/` | onyx-api |
| `backend/onyx/mcp_server/`, `backend/onyx/mcp_server_main.py`, `backend/onyx/oauth_provider/auth.py`, `extensions/agent-plugin/` | mcp-server |
| `deployment/tests/test_oauth_proxy.py`, `deployment/tests/test_next_oauth_discovery.py`, `backend/tests/unit/onyx/oauth_provider/test_native_client_cleanup.py`, `backend/tests/unit/onyx/oauth_provider/test_codex_response_reader.py` | mcp-server |
| `.github/workflows/mcp-compatibility.yml`, `.github/scripts/check-mcp-compatibility.py`, `deployment/tests/test_mcp_compatibility_probe.py` | mcp-server |
| `deployment/docker_compose/docker-compose.mcp-ci.yml`, `deployment/docker_compose/mcp-ci-web.conf`, `deployment/tests/test_mcp_compose.py`, `deployment/tests/test_mcp_canary_workflow.py` | mcp-server |
| `deployment/data/nginx/mcp.conf.inc.template`, `deployment/data/nginx/mcp_upstream.conf.inc.template` | mcp-server |
| `deployment/helm/charts/onyx/templates/mcp-server-deployment.yaml`, `deployment/helm/charts/onyx/templates/mcp-server-service.yaml`, `deployment/helm/charts/onyx/templates/mcp-server-servicemonitor.yaml`, `deployment/helm/charts/onyx/templates/ingress-mcp.yaml`, `deployment/helm/charts/onyx/templates/ingress-mcp-oauth-callback.yaml` | mcp-server |
| `backend/onyx/server/gateway/`, `backend/ee/onyx/server/gateway/` | llm-gateway |
| `backend/onyx/voice/`, `backend/onyx/server/manage/voice/`, `backend/onyx/db/voice.py` | voice |
| `backend/onyx/image_gen/`, `backend/onyx/server/features/image_generation/`, `backend/onyx/server/manage/image_generation/`, `backend/onyx/db/image_generation.py` | image-generation |
| `backend/onyx/agents/` | agent-runtime |
| `backend/onyx/agents/compaction.py` | agent-runtime, context-assembly |
| `backend/onyx/agents/tool_execution.py`, `backend/onyx/agents/tools.py` | agent-runtime, tools-framework |
| `backend/onyx/llm/`, `backend/onyx/server/manage/llm/`, `backend/onyx/db/llm.py`, `backend/onyx/db/model_configuration.py` | llm-providers |
| `cli/internal/parser/`, `cli/internal/models/events.go` | streaming-protocol |

## Backend: Craft

| Path | Component(s) |
|---|---|
| `backend/onyx/db/action_approval.py` | sandbox-egress-proxy |
| `web/src/sections/actions/PolicyToggle.tsx` | sandbox-egress-proxy |
| `web/src/sections/approvals/`, `web/src/lib/approvals/` | chat-frontend |
| `backend/onyx/server/features/scheduled_tasks/`, `backend/onyx/scheduled_tasks/`, `backend/onyx/db/scheduled_task.py`, `backend/onyx/background/celery/tasks/scheduled_tasks/`, `backend/onyx/background/celery/apps/scheduled_tasks.py` | craft-scheduled-tasks |
| `backend/onyx/tools/tool_implementations/scheduled_tasks/`, `backend/onyx/prompts/scheduled_task_tools.py` | craft-scheduled-tasks, tools-framework |
| `backend/onyx/server/features/sandbox/` | craft-sandboxes |
| `backend/onyx/server/features/sandbox/fair_use.py`, `backend/ee/onyx/server/features/sandbox/` | craft-sandboxes, rate-and-usage-limits |
| `backend/onyx/server/metrics/sandbox_fair_use.py` | craft-sandboxes, rate-and-usage-limits, observability |
| `backend/onyx/server/features/sandbox/usage_metering.py`, `backend/onyx/server/metrics/sandbox_usage.py` | craft-sandboxes, rate-and-usage-limits |
| `deployment/craft-runtime/`, `deployment/craft-fc/rootfs/` | craft-sandboxes |
| `backend/onyx/server/features/sandbox/file_copy_state.py` | craft-sandboxes, code-execution |
| `backend/onyx/db/sandbox.py`, `backend/onyx/background/celery/tasks/sandbox/tasks.py` | craft-sandboxes |
| `backend/onyx/sandbox_proxy/`, `deployment/helm/charts/onyx/templates/sandbox-proxy/` | sandbox-egress-proxy |
| `backend/onyx/server/features/microvm/api.py`, `backend/onyx/microvm/registry.py` | sandbox-egress-proxy |
| `backend/onyx/microvm/`, `backend/onyx/server/features/microvm/admin_api.py` | craft-sandboxes |
| `deployment/helm/charts/onyx/templates/sandbox-rbac.yaml`, `deployment/helm/charts/onyx/templates/network-policy-sandbox-egress.yaml`, `deployment/helm/charts/onyx/templates/craft-fc-preflight.yaml`, `deployment/helm/charts/onyx/templates/craft-fc-node-demand.yaml`, `deployment/helm/charts/onyx/scripts/craft-fc-preflight.sh` | craft-sandboxes |
| `deployment/helm/dev/`, `.zed/run-all-k8s.sh`, `.zed/process-compose.k8s.yaml` | craft-sandboxes |
| `microvm/` | craft-sandboxes |

## Frontend: chat and user surfaces

| Path | Component(s) |
|---|---|
| `web/src/app/app/`, `web/src/views/AppPage.tsx`, `web/src/views/SharedAppPage.tsx`, `web/src/views/SharedAppPage.test.tsx`, `web/src/views/SharedAppPageLoader.tsx`, `web/src/views/SharedAppPageLoader.test.tsx` | chat-frontend |
| `web/src/app/api/[...path]/route.ts` | chat-frontend |
| `web/next.config.js` | chat-frontend, plugins |
| `web/src/hooks/useChatController.ts`, `web/src/hooks/useChatSessionController.ts`, `web/src/hooks/useFeedbackController.ts`, `web/src/hooks/useMultiModelChat.ts`, `web/src/hooks/useChatSessions.ts`, `web/src/hooks/useQueuedMessageNavigation.ts`, `web/src/hooks/useContentEditable.ts` | chat-frontend |
| `web/src/sections/chat/`, `web/src/sections/sidebar/`, `web/src/lib/app/components/AccountPopover.tsx`, `web/src/lib/app/components/AboutDetails.tsx`, `web/src/sections/input/`, `web/src/lib/chat/`, `web/src/lib/chatScroll/`, `web/src/lib/chatFind/`, `web/src/lib/sandbox/`, `web/src/lib/sidebar/`, `web/src/lib/shortcuts/`, `web/src/lib/searchFilters/`, `web/src/sections/modals/ShareChatSessionModal.tsx` | chat-frontend |
| `web/src/lib/navigation/`, `web/lib/opal/src/navigation/`, `web/tools/oxlint/navigation/` | chat-frontend |
| `web/src/lib/timeline/` | chat-frontend |
| `web/src/lib/outputPanel/`, `web/src/sections/output-panel/` | chat-frontend |
| `web/src/lib/rehypeStreamingCursor.ts` | chat-frontend |
| `web/src/lib/answerText/`, `web/lib/dil/`, `web/src/lib/codeHighlight/`, `web/src/lib/widgets/` | chat-frontend |
| `web/src/lib/app/hooks.ts` | chat-frontend, whitelabelling-and-theme |
| `web/src/providers/IncognitoProvider.tsx` | chat-frontend, chat-persistence |
| `web/src/sections/model-selector/` | chat-frontend, llm-providers |
| `web/src/lib/search/streamingUtils.ts`, `web/src/app/app/services/streamingModels.ts` | streaming-protocol |
| `web/src/app/app/components/files/`, `web/src/sections/modals/UserFilesModal.tsx`, `web/src/sections/cards/FileCard.tsx` | file-store-and-user-files |
| `web/src/sections/modals/PreviewModal/`, `web/src/sections/file-preview/`, `web/src/lib/filePreview/` | chat-frontend |
| `web/src/sections/Suggestions.tsx` | chat-frontend |
| `web/src/lib/richInputTile.ts`, `web/src/lib/contentEditable.ts`, `web/src/lib/richInputMarks.ts` | chat-frontend |
| `web/src/app/app/customize/agents/` | agents-personas |
| `web/src/sections/customize/CustomizeAgent*.tsx` | agents-personas, plugins |
| `web/src/app/app/customize/`, `web/src/sections/customize/`, `web/src/lib/customize/`, `web/src/hooks/useBulkSelection.ts` | plugins, skills, chat-frontend |
| `web/src/app/app/settings/usage/` | observability |
| `web/src/views/settings/`, `web/src/app/app/settings/account/`, `web/src/app/app/settings/appearance/`, `web/src/app/app/settings/chat-preferences/`, `web/src/app/app/settings/layout.tsx`, `web/src/sections/settings/SettingsSidebarContent.tsx`, `web/src/providers/WideChatProvider.tsx`, `web/src/providers/AppearancePreferencesProvider.tsx`, `web/src/lib/appearance/` | chat-preferences |
| `web/src/views/settings/ThirdPartyAccessSettings.tsx`, `web/src/views/settings/PATModal.tsx`, `web/src/app/app/settings/third-party-access/` | auth-and-identity, federated-search |
| `web/src/views/settings/LLMGatewaySection.tsx` | llm-gateway |
| `web/src/hooks/useUserPersonalization.ts`, `web/src/sections/settings/Memories.tsx`, `web/src/sections/settings/MemoryFileLines.tsx`, `web/src/sections/settings/MemoryEditInput.tsx`, `web/src/refresh-components/modals/MemoriesModal.tsx` | chat-preferences |
| `web/lib/opal/src/components/file-tree/` | chat-preferences, skills |
| `web/src/lib/settings/`, `web/src/providers/SettingsProvider.tsx` | chat-preferences, whitelabelling-and-theme |
| `web/src/providers/VoiceModeProvider.tsx`, `web/src/hooks/useVoiceRecorder.ts`, `web/src/hooks/useVoicePlayback.ts`, `web/src/hooks/useVoiceStatus.ts`, `web/src/lib/streamingTTS.ts`, `web/src/sections/input/MicrophoneButton.tsx`, `web/src/components/voice/` | voice |
| `web/src/lib/projects/`, `web/src/sections/modals/AddInstructionModal.tsx` | projects |
| `web/src/lib/tools/` | plugins |
| `web/src/lib/tools/components/ToolsPopover.tsx` | plugins, chat-frontend |
| `web/lib/opal/src/hooks/useHoverPopover.ts` | chat-frontend |
| `web/src/lib/onboarding/` | chat-frontend |
| `web/src/sections/agents/` | agents-personas |
| `web/src/lib/notifications/`, `web/src/lib/banner/`, `web/src/sections/banners/BannerQueue.tsx`, `web/src/lib/app/components/NotificationsPopover.tsx`, `web/src/hooks/useNotifications.ts` | notifications |
| `web/src/app/nrf/`, `web/src/app/components/nrf/`, `web/src/lib/extension/` | desktop-widget-extensions, chat-frontend |
| `mobile/` | mobile-app |
| `mobile/src/chat/streamingModels.ts`, `mobile/src/chat/ndjson.ts` | mobile-app, streaming-protocol |
| `desktop/`, `widget/`, `extensions/`, `examples/widget-proxy/` | desktop-widget-extensions |

## Frontend: Craft

| Path | Component(s) |
|---|---|
| `web/tools/prepare-public-assets.cjs`, `web/tools/dilFrame.ts` | chat-frontend |
| `web/src/lib/docx/` | chat-frontend |
| `web/src/lib/csv.ts` | chat-frontend |
| `web/src/app/app/automations/`, `web/src/sections/scheduledTasks/`, `web/src/lib/scheduledTasks/`, `web/src/lib/timeline/chat/renderers/scheduledTasks/` | craft-scheduled-tasks |
| `web/src/app/admin/skills/` | skills |
| `web/src/views/SkillsPage.tsx`, `web/src/views/SkillEditorPage.tsx`, `web/src/sections/skills/`, `web/src/sections/modals/skills/`, `web/src/hooks/useUserSkills.ts`, `web/src/lib/skills/` | skills |

## Frontend: admin and platform

| Path | Component(s) |
|---|---|
| `web/src/sections/modals/NewTeamModal.tsx`, `web/src/sections/modals/NewTenantModal.tsx` | multi-tenancy |
| `web/src/lib/playground-onboarding/`, `web/src/sections/playground-onboarding/` | multi-tenancy |
| `web/src/lib/playground-trial/`, `web/src/sections/playground-trial/` | multi-tenancy |
| `web/src/lib/playground-sales/`, `web/src/sections/playground-sales/` | multi-tenancy |
| `web/src/app/admin/connector/`, `web/src/app/admin/connectors/`, `web/src/app/admin/indexing-status/` | cc-pairs-and-creds |
| `web/src/app/admin/document-processing/` | file-store-and-user-files |
| `web/src/lib/connectors/`, `web/src/views/admin/connectors/`, `web/src/lib/connector.ts`, `web/src/lib/fileConnector.ts`, `web/src/lib/googleDrive.ts`, `web/src/lib/gmail.ts` | connectors, cc-pairs-and-creds |
| `web/src/lib/connectors/edit/`, `web/src/views/admin/connectors/EditConnectorPage/` | connectors |
| `web/src/lib/connectors/checks/`, `web/src/views/admin/connectors/AddConnectorPage/components/CredentialChecksCard.tsx`, `web/src/views/admin/connectors/ConnectorDetailPage/PairChecksCard.tsx`, `web/src/views/admin/connectors/ConnectorDetailPage/CheckRunPopover.tsx` | connector-capability-checks |
| `web/src/lib/credentials/`, `web/src/lib/ccPair.ts`, `web/src/hooks/useCCPairs.ts`, `web/src/app/connector/oauth/` | cc-pairs-and-creds |
| `web/src/lib/indexAttempt.ts`, `web/src/hooks/useIndexAttemptStageMetrics.ts`, `web/src/lib/targeted_reindex.ts` | indexing-pipeline |
| `web/src/app/admin/index-settings/`, `web/src/views/admin/IndexSettingsPage/`, `web/src/lib/searchSettings/`, `web/src/app/admin/documents/` | document-index |
| `web/src/app/admin/documents/sets/`, `web/src/hooks/useGroups.ts`, `web/src/hooks/useShareableGroups.ts`, `web/src/lib/hooks/useDocumentSets.ts`, `web/src/sections/cards/DocumentSetCard.tsx` | access-control |
| `web/src/sections/knowledge/`, `web/src/lib/hierarchy/` | agents-personas, access-control |
| `web/src/app/admin/federated/`, `web/src/components/admin/federated/`, `web/src/hooks/useFederatedOAuthStatus.ts`, `web/src/app/federated/oauth/`, `web/src/components/chat/FederatedOAuthModal.tsx` | federated-search |
| `web/src/app/admin/groups*/`, `web/src/app/ee/admin/groups/`, `web/src/views/admin/GroupsPage/` | access-control, authorization |
| `web/src/sections/admin/AdminListHeader.tsx` | access-control, auth-and-identity |
| `web/src/lib/permissions/` | authorization |
| `web/src/app/admin/scim/`, `web/src/app/admin/users/`, `web/src/app/admin/service-accounts/`, `web/src/app/ee/admin/scim/`, `web/src/app/ee/admin/service-accounts/`, `web/src/views/admin/ScimPage/`, `web/src/views/admin/ServiceAccountsPage/`, `web/src/views/admin/UsersPage/` | auth-and-identity |
| `web/src/hooks/useScimToken.ts`, `web/src/hooks/useAdminUsers.ts`, `web/src/hooks/useUsers.ts`, `web/src/hooks/useUserCounts.ts`, `web/src/providers/UserProvider.tsx`, `web/src/lib/hooks/useCaptcha.ts` | auth-and-identity |
| `web/src/app/admin/sso-providers/`, `web/src/app/admin/security-and-hardening/`, `web/src/app/admin/oauth-test/`, `web/src/views/admin/SSOProvidersPage.tsx`, `web/src/views/admin/SecurityHardeningPage.tsx`, `web/src/views/admin/RetentionField.tsx`, `web/src/sections/modals/sso/` | auth-and-identity |
| `web/src/app/auth/`, `web/src/sections/auth/`, `web/src/app/oauth-config/`, `web/src/app/oauth/`, `web/src/lib/oauth/`, `web/src/app/anonymous/` | auth-and-identity |
| `web/src/app/oauth-provider/`, `web/src/sections/oauth-provider/`, `web/src/lib/oauth-provider/`, `web/src/lib/sso/`, `web/src/lib/users/`, `web/src/lib/auth/` | auth-and-identity |
| `web/src/app/admin/agents/`, `web/src/lib/agents/`, `web/src/views/AdminAgentsPage.tsx`, `web/src/sections/modals/agents/`, `web/src/app/ee/agents/stats/` | agents-personas |
| `web/src/sections/modals/SharePeoplePicker.tsx`, `web/src/sections/modals/TransferOwnershipView.tsx`, `web/src/sections/modals/ShareAccessTable.tsx` | agents-personas, skills, plugins |
| `web/src/app/admin/chat-preferences/` | chat-preferences |
| `web/src/lib/hostedPages/`, `web/src/sections/hosted-pages/`, `web/src/app/artifacts/`, `web/src/app/admin/artifacts/`, `web/src/views/admin/HostedPagesPage.tsx` | hosted-pages |
| `web/src/views/admin/ChatPreferencesPage.tsx`, `web/src/views/admin/ChatTaskModelSettings.tsx` | chat-preferences, llm-providers |
| `web/src/app/admin/default-models/`, `web/src/app/admin/ai-providers/`, `web/src/views/admin/LanguageModelsPage.tsx`, `web/src/views/admin/AIProvidersPage.tsx`, `web/src/sections/modals/languageModels/`, `web/src/lib/languageModels/`, `web/src/lib/hooks/useLLMProviderOptions.ts` | llm-providers |
| `backend/onyx/llm/decisions/` | llm-providers |
| `web/src/app/admin/llm-gateway/`, `web/src/views/admin/LLMGatewayPage/` | llm-gateway |
| `web/src/lib/voice/` | voice |
| `web/src/app/admin/integrations/` | plugins |
| `web/src/app/admin/plugins/` | plugins, skills |
| `web/src/sections/integrations/`, `web/src/lib/integrations/`, `web/src/sections/oauth/IntegrationOAuthCallback.tsx` | plugins |
| `web/src/sections/plugins/`, `web/src/lib/plugins/`, `web/src/sections/modals/plugins/` | plugins |
| `web/src/sections/marketplaces/`, `web/src/lib/marketplaces/` | skills, plugins |
| `web/src/sections/actions/`, `web/src/lib/mcp/`, `web/src/app/mcp/oauth/` | plugins, mcp-and-custom-tools |
| `web/src/app/mcp/[[...path]]/` | mcp-server |
| `web/src/app/admin/bots/`, `web/src/lib/updateSlackBotField.ts` | slack-bot |
| `web/src/app/admin/discord-bot/` | discord-bot |
| `web/src/views/admin/SpendingLimitsPage/`, `web/src/lib/spendingLimits/`, `web/src/app/ee/admin/spending-limits/` | rate-and-usage-limits |
| `web/src/app/admin/billing/`, `web/src/lib/billing/`, `web/src/components/GatedContentWrapper.tsx`, `web/src/sections/modals/DowngradeToCommunityModal.tsx`, `web/src/components/errorPages/AccessRestrictedPage.tsx`, `web/src/providers/ProductGatingWrapper.tsx`, `web/src/hooks/useLicense.ts`, `web/src/hooks/useBillingInformation.ts` | billing |
| `web/src/proxy.ts`, `web/src/app/ee/layout.tsx`, `web/src/app/ee/EEFeatureRedirect.tsx` | editions-and-gating |
| `web/src/app/admin/hooks/`, `web/src/ee/views/admin/HooksPage/`, `web/src/ee/hooks/` | hooks |
| `web/src/app/ee/admin/standard-answer/`, `web/src/components/standardAnswers/` | standard-answers |
| `web/src/app/ee/admin/performance/`, `web/src/app/ee/admin/usage-and-analytics/`, `web/src/app/ee/admin/query-history/`, `web/src/app/ee/admin/export-logs/`, `web/src/app/admin/tracing/`, `web/src/app/admin/systeminfo/`, `web/src/views/admin/TracingPage/`, `web/src/views/admin/UsageAndAnalyticsPage/`, `web/src/views/admin/CostOverridesPanel.tsx`, `web/src/views/admin/PerUserUsagePanel.tsx`, `web/src/views/admin/SystemUsagePanel.tsx` | observability |
| `web/src/sections/usage/`, `web/src/lib/usage/`, `web/src/lib/tracing/` | observability |
| `web/src/lib/analytics/` | observability, editions-and-gating |
| `web/src/app/ee/admin/theme/`, `web/src/lib/app/components/Logo.tsx`, `web/src/lib/app/components/LanguageSelect.tsx`, `web/src/lib/analytics/shared.tsx` | whitelabelling-and-theme |
| `web/src/app/admin/web-search/`, `web/src/views/admin/WebSearchPage/`, `web/src/lib/webSearch/` | web-search |
| `web/src/lib/imageGeneration/` | image-generation |
| `web/src/views/admin/ServiceStatusPage/SandboxSection.tsx`, `web/src/lib/sandbox-status/` | craft-sandboxes |

---

## Not mapped

No component owns these paths. Read the reason before you change one. To list
the admin routes and check that each has a row above, run
`grep -oE 'path: "/admin[^"]*"' web/src/lib/admin-routes.ts | sort -u`.

| Path | Reason |
|---|---|
| `backend/onyx/server/features/suggested_questions/` | The playground's suggested questions on the chat page. No component documents them yet. |
| `backend/onyx/kg/`, `backend/onyx/db/entities.py`, `backend/onyx/db/entity_type.py`, `backend/onyx/db/relationships.py`, `backend/onyx/db/kg_config.py`, `backend/onyx/db/kg_temp_view.py`, `backend/onyx/configs/kg_configs.py`, `backend/onyx/server/kg/` | The knowledge graph is an incomplete feature. Its tables, config and `/admin/kg` API exist, but no pipeline fills the tables and no admin page uses them. The tool cannot run (Known issues of [[tools-framework]]). Keep the code when you clean up nearby code. |
| `backend/onyx/db/models.py`, `backend/onyx/db/enums.py` | Models and enums for every table. Look up the components that own the tables the diff touches. |
| `backend/onyx/db/dal.py`, `backend/onyx/db/utils.py`, `backend/onyx/db/constants.py`, `backend/onyx/db/pydantic_type.py`, `backend/onyx/db/README.md`, `backend/onyx/db/_deprecated/` | Database helpers that every component uses. |
| `.devcontainer/` | Developer container image. No product surface reads it. |
| `web/src/sections/dev/`, `web/src/lib/dev/` | Development-only example rows (seeds and fixture ids) that preview pages with sample data. No customer sees them. |
| `backend/alembic/` | Migrations. Read the component that owns the table being migrated. |
| `backend/supervisord.conf` | The process list of the background container in Docker Compose. Read the component of the worker you change; [[background-jobs]] has the queue rules. |
| `web/src/lib/types.ts` | Shared API types for many components. Look up the component that owns the type the diff touches. |
| `terraform-provider-onyx/CHANGELOG.md` | Release notes of every provider resource. Read the component of the resource that the entry is about. |
| `web/src/lib/constants.ts` | Shared URLs and environment-derived constants for many components. Look up the component that reads the constant the diff touches. |
| `web/src/lib/dateUtils.ts` | Date and time formatting helpers for many components. Look up the component that calls the helper the diff touches. |
| `web/src/lib/hooks.ts` | Shared hooks for many components (`useLlmManager` belongs to llm-providers). Look up the component that owns the hook the diff touches. |
| `documentation/` | Customer docs (Mintlify). `documentation/AGENTS.md` sets their rules, and `documentation/audit/` maps each page to the components it describes. A code change updates the page that covers it. |
| `backend/onyx/db/seeding/`, `backend/onyx/seeding/`, `backend/ee/onyx/server/seeding.py` | Seed data for rows that several components own. The default agent and the built-in tool rows come from migrations. |
| `backend/onyx/evals/`, `backend/onyx/server/evals/`, `backend/ee/onyx/server/evals/` | The eval harness. Read the component being evaluated. A prompt or retrieval change needs an eval, not only a unit test. |
| `backend/onyx/main.py`, `backend/ee/onyx/main.py`, `backend/onyx/setup.py` | App assembly: router and middleware registration and startup. Read the component of each router or middleware you change. |
| `backend/onyx/cache/`, `backend/onyx/redis/`, `backend/onyx/key_value_store/`, `backend/onyx/db/encrypted_kv_store.py`, `backend/onyx/db/kv_store.py` | Cache and key-value libraries. Fences, rate limits and the stream buffer use them, so check the callers. |
| `backend/onyx/error_handling/` | `OnyxError` and the error codes that clients see. |
| `backend/onyx/utils/` | Shared helpers. Check the callers. |
| `backend/onyx/configs/`, `backend/ee/onyx/configs/app_configs.py`, `backend/shared_configs/` | Settings for every area. Read the component that documents the setting. |
| `backend/onyx/server/runtime/` | `OnyxRuntime` resolves a setting from the database, the cache, env vars and defaults. |
| `backend/onyx/server/middleware/api_prefix.py` | Removes the API prefix from a request path for the middlewares that match on routes. |
| `backend/onyx/server/manage/get_state.py`, `backend/onyx/server/manage/models.py`, `backend/onyx/server/models.py`, `backend/onyx/server/playground.py`, `backend/onyx/server/utils.py`, `backend/onyx/server/utils_vector_db.py` | Health, version and auth-type probes, the playground restrictions, and models and helpers that many routes share. |
| `deployment/`, `docker-bake.hcl` | Deployment files. Read the component of the service you deploy. |
| `backend/Dockerfile`, `backend/Dockerfile.model_server`, `web/Dockerfile` | Image builds. `.github/workflows/deployment.yml` sets their build args, such as the version and the git details on the About page. |
| `deployment/data/nginx/`, `cli/internal/deploy/deployfiles/embedded/data/nginx/` | Reverse-proxy templates. The `cli/` copies are generated: run `ods generate-compose --write` after you change `deployment/data/nginx/`. |
| `cli/` | The Onyx CLI client. Only its packet parser has an owner (streaming-protocol). |
| `tools/`, `backend/scripts/`, `backend/lint/`, `backend/requirements/`, `backend/pytest.ini`, `.vscode/env.web_template.txt` | Developer tooling and dependency files. |
| `.vscode/launch.json`, `.vscode/tasks.json`, `.zed/debug.json`, `.zed/tasks.json` | Editor run and debug configurations for local development. |
| `web/src/lib/common/` | App components meant for any feature: the list states `NoResults` and `NoItems`, and `GridSearchInput`. The agents catalog is their only caller so far. Check the callers. |
| `web/.oxlintrc.json` | Lint config for `web/`, with the design-system, layout, navigation, and React Compiler baselines. A file in a baseline only warns for its listed rules. When you move a baselined file, change its path; never add a new file (`web/AGENTS.md`). |
| `AGENTS.md` | Repository-wide standards for agents. Read it before changing the repository. |
| `web/AGENTS.md` | Frontend standards for every agent. Read it before you work in `web/`. |
| `web/playwright.config.ts` | Shared Playwright projects, retry settings, and reporters for end-to-end tests. |
| `backend/AGENTS.md` | Backend standards for every agent: workers, migrations, tests, errors and tracing. Read it before you work in `backend/`. |
| `AGENTS.md` | Repo-wide agent guidance (`CLAUDE.md` links to it): setup, the hook runner, docs, the feature map, writing and testing rules. |
| `contributing_guides/best_practices.md` | Code standards for contributors across the repository. |
| `pyproject.toml`, `uv.lock` | Python dependencies and tool config for the repo: uv, ruff and ty. `uv.lock` pins the resolved versions. The ruff per-file ignores hold the C901 ratchet list, which only shrinks. |
| `backend/.gitignore` | Git ignore rules for local backend files. No product surface reads it. |
| `web/bun.lock` | The `web/` dependency lockfile. `bun install` writes it; do not edit it by hand. |
| `web/package.json`, `web/jest.config.js`, `web/tsconfig.json`, `web/tsconfig.types.json` | Dependencies, scripts, Jest projects and TypeScript path aliases for all of `web/`. A workspace package under `web/lib/` adds its alias here (`@opal/*`, `@onyx-ai/dil/*`). Read the component whose code the change serves. |
| `web/.type-coverage-baseline.yaml` | Type-coverage floor of each `web/` directory. The `typescript-check` pre-commit hook fails when a directory falls below its floor (`web/AGENTS.md`, Tests). |
| `.github/` | CI. Read the workflow. |
| `.pre-commit-config.yaml` | The pre-commit hooks of every area. Read the hook and the script it runs. |
| `web/src/app/ee/admin/` | A second admin route tree. `web/src/proxy.ts:EE_ROUTES` rewrites the `/admin/...` paths it lists to this tree. Check `EE_ROUTES` before you decide which copy serves an `/admin/...` path. |
| `web/src/lib/admin-routes.ts`, `web/src/lib/admin-sidebar-utils.ts`, `web/src/lib/adminNavLabels.tsx`, `web/src/app/admin/layout.tsx` | The admin route list, the sidebar that filters it by permission and feature flag, its labels, and the admin shell. A new admin route needs its own row above. |
| `web/src/lib/types.ts` | Frontend types that many components share, such as `Permission`, which must match `backend/onyx/db/enums.py`. Check the callers. |
| `web/src/lib/swr-keys.ts` | The SWR cache keys of the whole app. A key belongs to the component that fetches it; invalidate through the key, never a string literal. |
| `web/src/lib/types.ts` | Shared frontend types for users, preferences, permissions, and connectors. Read the component that owns the changed type. |
| `web/src/sections/admin/` | Admin UI that several admin pages share, such as `ProviderCard` (Tracing, Voice, Web Search) and the Lite-mode indexing notice. Read the calling page's component. |
| `web/src/components/`, `web/src/refresh-components/`, `web/src/layouts/`, `web/lib/opal/`, `web/lib/shared/`, `web/src/hooks/useContainerCenter.ts`, `web/src/hooks/usePaginatedFetch.ts`, `web/src/hooks/useUnsavedChangesGuard.ts`, `web/src/hooks/useDraft.ts` | Shared UI. Read the calling component, and the Opal rules in `web/AGENTS.md`. |
| `web/src/app/layout.tsx`, `web/src/app/page.tsx`, `web/src/app/not-found.tsx`, `web/src/app/providers.tsx`, `web/src/providers/AppProvider.tsx`, `web/src/app/globals.css`, `web/src/app/css/`, `web/src/app/fonts/`, `web/tailwind-themes/`, `web/src/i18n/`, `web/public/` | The app shell, global styles, fonts, translations and static assets. |
