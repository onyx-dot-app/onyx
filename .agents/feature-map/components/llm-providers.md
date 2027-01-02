# LLM Providers

> Admins configure LLM providers, their models and the default model for each
> task, and a factory resolves the model for every call. The factory builds
> `LitellmLLM`, the wrapper that owns streaming, retries and managed-key cost
> tracking.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. The access check is CE code, but user groups are EE, so
restricting a provider to groups needs EE.

---

## User experience

- **An admin** adds a provider on AI Providers (`/admin/ai-providers`:
  OpenAI, Anthropic, Bedrock, Ollama, an OpenAI-compatible endpoint and
  others), enters credentials, and picks which models users can see. On AI
  Models (`/admin/default-models`) they choose the default chat model, the chat
  naming and search selection models, the default image model and,
  optionally, a router model for Auto mode. They set the image captioning
  (vision) model on Index Settings.
  Each provider card on AI Providers has a "Default X" tag per role it serves
  (`sections/modals/languageModels/defaults.tsx:useProviderDefaultRoles`): the
  defaults it holds, and on the chat default's provider also chat naming,
  search selection and memory while they are left on Chat Default.
  When they create a provider or change its key, the page runs a test call
  first. A bad credential or an unknown model fails the test, and nothing is
  saved. The page runs this test, not the save API.
- **An admin** connects decision providers from the Decisions group of Add
  Provider on AI Providers. A decision model can be the Search Decision
  Model, which internal search uses to rank and expand sections.
- **One provider holds every model its type offers.** For OpenAI, OpenRouter,
  Vercel AI Gateway and Zoom, one row (the merged home row) holds the type's
  chat, decision and voice models, and one modal edits them. Rows saved one per
  section before keep their section, and each still has its own name, key,
  access and delete.
- **A user** picks a model per chat, or keeps the agent's model, or the
  workspace default. Tokens and, where the model supports it, reasoning stream
  in. A short network failure before the first token retries without notice.
  A failure after the first token ends the answer where it stopped.
- **A picked model belongs to its chat**, as the chat's actions do. A chat
  that exists saves it when the user picks it. A move to another chat or to
  New Session shows that place's own model: the chat's
  saved model, else the agent's, else the user's default, else the workspace
  default. A pick on the new chat page is not kept: it goes only to the chat
  that the first send creates (`lib/hooks.ts:useLlmManager`).
  A multi-model selection follows the same rule, but no chat saves it: a
  move drops it, and only the chat that a send creates keeps it
  (`hooks/useMultiModelChat.ts`).
- **When a user's choice is not allowed** (a provider restricted to other
  groups or other agents, a deleted model, or a model that the admin turned
  off), the chat silently uses the workspace default. The user sees no error.
  A chat that chose the model before shows and uses the default too.
- **An admin who deletes a provider** clears it from every agent and personal
  default that used it. Those chats fall back to the workspace default.
- **An admin who turns a model off** clears each personal default that names
  it (`db/llm.py:clear_personal_defaults_for_turned_off_models__no_commit`).
  The user's setting then reads Global Default, also after the model is
  turned on again.

---

## Scope

This component owns provider and model configuration, provider access rules,
the per-task model designations ("model flows"), model resolution for each
call, the `LitellmLLM` wrapper and its request shaping, the model catalog,
the LiteLLM patches, cooperative cancellation of a model call, and Decision
Models.

Its neighbours own:
- [[observability]]: `LLMFlow` tags, generation spans, tracing providers and
  the `user_usage` rollup.
- [[rate-and-usage-limits]]: the managed-key cost cap that `_track_llm_cost`
  feeds.
- [[llm-gateway]]: exposing these providers as an external API.
- [[chat-preferences]]: the task-model selectors on the Chat Preferences page
  and the personal default model setting.
- [[voice]]: the voice runtime that reads the STT and TTS defaults.
- [[image-generation]]: the image models that chat rows hold, and the
  IMAGE_GENERATION role that picks the one in use.

---

## Architecture

**Per-turn resolution.** Before the turn starts,
`chat/process_message.py:_select_models` resolves one model for each requested
override (a multi-model turn has several), else for the message's
`LLMOverride`, else the session's. It runs the managed-key cost check on each
model. `llm/factory.py:get_llm_for_persona` picks the model in this order: the
override (by `model_configuration_id`, else provider name plus model), then
`Persona.default_model_configuration_id`, then the CHAT default. It then calls
`db/llm.py:can_user_access_llm_provider`. A missing model or a failed access
check falls back to the CHAT default with a log warning, not an error. So does
a model whose `is_enabled` is false, a router included: the save of a routing
model turns it on. The web applies the same rule when it
resolves a saved choice (`lib/hooks.ts:getValidLlmDescriptorForProviders`).

**Access matrix.** `can_user_access_llm_provider` decides who may use a
provider. MANAGE_LLMS bypasses the group check, never the agent check.

| Provider has | `is_public` true | `is_public` false |
|---|---|---|
| no groups, no agents | every user | only MANAGE_LLMS holders |
| agents only | every user, only with a listed agent | only with a listed agent |
| groups only | every user | group members and MANAGE_LLMS holders |
| groups and agents | every user, only with a listed agent | group check and agent check |

**Building the client.** The factories and the public search API build the
`LLMProviderView` from the chosen model's saved configuration only. That
configuration applies even to a dated variant that provider listings hide.
**Capabilities.** A model's capabilities are a fact about the model, never a
per-row copy. `llm/capabilities.py:model_capabilities` resolves them in one
pathway: the static catalog (voice catalog, then the vendored catalog through
`find_model_obj`), else the facts stored on the row for a model the catalog does
not know (discovery results, an admin's choices), else the type's default
(`model_supports_chat`). `ModelConfiguration.llm_model_flow_types` returns
`row_model_capabilities`, limited to what the row may hold; writers diff
`stored_flow_types`. SQL filters use `db/llm.py:model_capability_clause`, which
matches decision and voice capabilities by catalog name and the rest by stored
flow. `ModelConfiguration.llm_model_flows` loads with `lazy="selectin"`, so every
view reads flows in one query per batch of models, not one per model.
`ModelConfigurationView.capabilities_from_catalog` tells clients when the catalog
decides a model's capabilities. The Custom Models form reads the same fact for
typed names from `GET /admin/llm/catalog-capabilities` and locks the input type
of a known model to the catalog's value.
`llm/factory.py:llm_from_provider` resolves
`max_input_tokens` (configured value, else the model catalog) and temperature
(session, then model default, then user default, then `GEN_AI_TEMPERATURE`). It
rejects a model without CHAT capability. `llm/factory.py:get_llm` first
resolves the provider that serves the call
(`llm/api_surfaces.py:resolve_serving_provider`): a Claude deployment of an
`azure` row is served as `anthropic` at `{origin}/anthropic` (Azure AI
Foundry's Anthropic Messages API, key as `x-api-key`; Azure AD tokens do not
reach it; an Azure Claude deployment with no endpoint is refused). A
provider-level deployment name decides, else `model_configuration.base_model`,
else the model name. `base_model` is the model behind an aliased deployment
and, with no provider-level deployment, the model's identity for every
capability and cost decision (`llm/model_capabilities.py:model_identity_names`;
`LLMConfig.catalog_model` is the name usage pricing passes as `served_model`).
The request policy, the LiteLLM route, prompt caching and the `custom_config`
kwargs all follow that provider, and so do the catalog lookups for a saved
model: the default context window
(`llm/model_capabilities.py:configured_model_max_input_tokens`), vision and
reasoning. `LLMConfig.model_provider` is the serving provider, so lookups of
the saved model go by `model_configuration_id`, never by provider name. The Azure
form lists a resource's ready deployments, each with its `base_model`, through
`POST /admin/llm/azure/available-models`; image deployments become opt-in
image rows. A Target URI with a deployment pins the provider to one chat
model. The Azure form keeps a sole enabled alias or selects the deployment
by name. The save rejects multiple enabled chat models, including retained
rows. For older providers with several enabled chat models, only a match by deployment
name is available. The picker, agent choices and chat factory share
`db/llm.py:fixed_azure_chat_model_ids`. The factory checks saved overrides
and chat defaults before it builds the client. On an edit the listing also refreshes the stored `base_model` of
existing rows (`db/llm.py:sync_model_configurations`). The Azure image
catalog (`GET /admin/image-generation/catalog/azure`) lists image models only
so the form can classify a typed name; none are recommended. `get_llm` calls `policy_fn` with the
serving provider to get the
`LlmRequestPolicy`, then merges the request and env headers, then the provider
headers (`_build_provider_extra_headers`), then the policy headers and model
kwargs. The Azure form adds Foundry resources, so the Custom Models picker
(`GET /admin/llm/custom-provider-names`) does not offer `azure_ai`; existing
`azure_ai` rows keep working.

**Purpose.** `llm_provider.purpose` (`LLMProviderPurpose`: chat, decision or
voice) is the one section of AI Providers a row serves.
`llm/capabilities.py:PURPOSE_FLOW_TYPES` lists the capabilities each purpose's models may
carry: chat rows hold chat, vision, reasoning and image models; decision rows
only DECISION models; voice rows only STT and TTS models.
`llm/capabilities.py:provider_purposes` lists the purposes each type can serve.
`llm/capabilities.py:row_flow_types` widens this for a type's merged home row
(`_MERGED_HOME_PURPOSE`: chat for OpenAI, OpenRouter and Vercel, voice for
Zoom), which may hold every capability its type offers.
`PUT /admin/llm/provider` saves chat and voice rows
(`resolve_upsert_purpose`), and a merged row's decision models through the
same save: a model sent with `supports_decisions` gains DECISION once the live
or bundled catalog confirms it. `PUT /admin/llm/decision-provider` saves
decision rows. Each refuses a model with a capability its row cannot hold. Lookups by provider type for an LLM
call (`fetch_first_llm_provider`, the name and type lookups) read chat rows
only (`chat_provider_clause`). Revision `a466739e2e2a` split the older mixed
rows.

**Capabilities and roles.** `LLMModelFlow` rows join a `ModelConfiguration`
to an `LLMModelFlowType`: a capability (chat, vision, reasoning, decisions,
image generation). A role (`ModelRole`) is a job the deployment gives one
model. `model_role` (`ModelRoleAssignment`) has one row per role; no row, or a
null model, leaves the role empty. `db/llm.py:ROLE_REQUIREMENTS` lists the
capabilities each role needs. Contextual RAG is not a role: its model is on
the search settings ([[document-index]]).

| Factory | When the role is empty |
|---|---|
| `get_default_llm` (CHAT) | raises `ValueError` |
| `get_default_llm_with_vision` (IMAGE_PROCESSING) | returns `None`; image summarization is off |
| `get_default_utility_llm` (CHAT_NAMING, SEARCH_SELECTION, MEMORY_DREAMING) | returns `None`; caller uses its own model |
| `get_search_selection_llm` | returns the caller's `fallback`, never the naming model |
| `get_contextual_rag_llm_for_search_settings` | not a role; returns `None` when neither these nor the PRESENT search settings name a model |

AUTO_APPROVAL (the Auto Approve Model) takes only a decision model. The admin
AUTO_APPROVAL (the Auto Approve Model) takes only a model with the DECISION
capability, also one that can chat. The admin sets and clears it in the
Decisions section of Default Models
(`views/admin/ChatTaskModelSettings.tsx:AutoApprovalModelSetting`; unset reads
"Disable Auto Approval" with `SvgSlash`, not Chat Default) through
`POST`/`DELETE /admin/llm/default-auto-approval`, and the admin listing and
the member listing (`GET /llm/provider`) return it as `default_auto_approval`;
the composer's approvals menu (Manual or Auto) reads the member one. It is not an optional role in the
provider modal's default changes: one remaining decision model takes it over,
two or more also offer "Disable Auto Approval", and with none the role clears
and each chat acts as Manual. The chat run store builds its `DecisionClient` with
`llm/factory.py:get_auto_approval_client` (`get_role_decision_client` with
`decision_only=False`) for each Ask call in a chat in the Auto approval mode ([[mcp-and-custom-tools]]
Chat approvals), and so does the sandbox proxy for a request of a chat VM
command ([[sandbox-egress-proxy]]). It answers one predicate and gives no reason;
a call is safe only at `AUTO_APPROVAL_MIN_SAFE_PROBABILITY` (0.9) or more. It
has no fallback: with no model, an Auto call asks, because the model that made a
call must not judge it.

`get_default_utility_llm` runs the managed-key cost check itself and skips the
user access check. An admin designation applies
to every user.

**Enabled models.** `ModelConfiguration.is_enabled` means that the admin
enabled the model on its provider, so model pickers show it; each picker also
filters by capability. Migration `a4c7e1f93b20` renamed the column from
`is_visible`. The API keeps `is_visible` as a deprecated alias
(`server/manage/llm/models.py:EnabledModelFields`): requests may send it, and
`is_enabled` wins when both are sent; responses echo it with the same value.

**Setting a role.** `db/llm.py:set_role_model` upserts the role's row after
`model_can_hold_role` checks the model's capabilities; `clear_role` deletes it.
Holding CHAT, IMAGE_PROCESSING, STT, TTS or IMAGE_GENERATION (`_ENABLED_ROLES`)
enables the model. The other roles do not, so a disabled model can be the
naming or selection model and stay out of the chat picker. A provider edit
cannot remove, disable (for the enabled roles) or strip a capability from a model
that holds a role (`_validate_provider_model_defaults`, and
`apply_image_model_changes__no_commit` for the image models), or remove a model
that Contextual Retrieval uses.

**One save.** `PUT /admin/llm/provider` also carries `default_changes` (roles
to move or clear; a model with no `provider_id` is on the provider being saved)
and `image_models` (select, deselect or rename, by name, with `is_enabled`).
`upsert_llm_provider` applies them in the provider's transaction, so a save
never half-applies. A sent image model gets a row with the IMAGE_GENERATION
flow; a deselected one keeps its row, hidden. The chat list
(`model_configurations`) omits image models, so an omitted row with that flow
keeps its row and selection. When the save leaves no image default and selects
an image model, the first one selected takes the role, unless
`default_changes` clears it.
`chat_default_candidate` names a model to make the chat default only if it can
serve chat: a first provider's typed model, whose capabilities the client does
not know.

**Local models.** `llm/local.py:LocalLLM` turns a callback's assistant message
into generation events. The dev workspace's `DemoLLM` and runtime tests'
`FakeModelClient` share this path. Both use the same cancellation and deadline
scope as `LitellmLLM`. To test provider translation, use `ScriptedLLM` in
`backend/tests/unit/onyx/agents/fakes.py` for raw deltas or the `mock_llm`
fixture in `backend/tests/integration/conftest.py` for HTTP requests.

**The wrapper.** `llm/multi_llm.py:LitellmLLM` has two layers. `invoke_raw` and
`stream_raw` return provider chunks (`ModelResponseStream`). `invoke` and
`stream` add the event layer (`GenerationEvent`, see `backend/onyx/llm/README.md`)
and open a generation span. These typed calls translate semantic tool permissions
into provider-compatible tool definitions and choices without changing the runtime's
execution policy. The agent runtime (`agents/runtime.py`) uses `stream`; the gateway
uses the raw layer and opens its own spans. `_completion` shapes the request
for each model family and provider. Supported OpenAI and Azure requests mark every
flagged user message of the cacheable prefix and every tool result with explicit cache
breakpoints after message normalization. The flag travels on the serialized
message (`llm/prompt_cache/providers/openai.py:CACHE_BREAKPOINT_FLAG`), so
transforms that add or remove messages keep it. A transform that replaces a
message must copy the flag. Cache endpoint
checks run under the same environment lock as each dispatch. The lock releases
before retry handling; removing cache options prevents later attempts from adding
markers again. When a provider 400 names a
reasoning, temperature, or explicit-cache kwarg, `_completion` retries without it
(`_retry_attempts`). A cache fallback also removes the breakpoint markers. It
never drops tools, tool choice or messages during that retry; the one message
edit is the removal of rejected `reasoning_items`
([[#openai-reasoning-items-replay]]). Typed requests with tool choice `NONE`
keep their tool definitions ([[#none-tool-choice-keeps-tools]]). `_track_llm_cost` counts
cost only when usage limits are on and the key is Onyx-managed. Per-user usage comes from
spans, not from this call.

**Env-only provider config.** Some `custom_config` keys have no LiteLLM kwarg
(for example, some cloud credentials). `LitellmLLM` puts them into
`os.environ` for one call through `llm/multi_llm.py:temporary_env_and_lock`.
That call holds the write side of the process-wide `_env_rwlock`, and every
other call holds the read side, so no concurrent call sees the injected
secrets. `invoke_raw` streams and reassembles such a call to release the write
lock after connection setup. Lock waits count against the call deadline.
`server/security/store.py:llm_custom_config_env_injection_enabled` is always
false on multi-tenant: process-wide env vars are safe only when one admin owns
the deployment. With injection off, the keys are dropped with a warning and no
call takes the lock. Only provider credential names pass
`llm/custom_config_mapping.py:is_injectable_env_key`: names that change a
credential chain, an endpoint, a file path, a proxy, TLS trust or the runtime
(`AWS_*`, `AZURE_*`, `GOOGLE_*`, `*_URL`, `*_FILE`, `SSL_*`, `PYTHON*`, ...)
or that the server process already sets are dropped at call time, refused by
`temporary_env_and_lock`, and refused with a 400 on provider save and test
(`unsafe_custom_config_problems`). The same check refuses Vertex credentials
that read a local file, run a program, or send a request to a host other than
Google or the AWS instance metadata service
(`natural_language_processing/vertex_auth.py:validate_vertex_credentials`).
The Vertex image provider and Vertex embeddings run the same check before they
use the credentials.

**Model catalog.** `llm/model_catalog.py` is the source for prices, limits and
capabilities. It fetches each provider's `price_table/<provider>.json` from the
`main` branch on GitHub, with a TTL and a negative cache. The vendored copy is
the floor when the fetch fails or `ONYX_AIRGAPPED` is set.

**Playground models.** On the playground (`IS_PLAYGROUND`), every tenant runs on
Onyx's keys, so `llm/playground_models.py` bounds the models by price, not by
name. A model is offered when it is recommended, has a catalog price, and costs
at most `PLAYGROUND_MAX_OUTPUT_COST_PER_MTOK` per million output tokens. A
provider's default is its recommended default if that costs at most
`PLAYGROUND_DEFAULT_MAX_OUTPUT_COST_PER_MTOK`, else the most expensive offered
model under it. Both limits are env settings in `shared_configs/configs.py`,
read at startup. Tenant provisioning
(`ee/onyx/server/tenants/provisioning.py:configure_default_api_keys`) shows only
offered models and picks that default, for Vertex too: on the playground, Onyx's
Vertex credentials count as Onyx-managed ([[rate-and-usage-limits]]), so its
spend lands on the ceiling like the key-based providers'. On every auto-update
sync, the playground re-applies
the rule to each provider's models
(`backend/onyx/llm/well_known_providers/auto_update_service.py:_offered_on_playground`):
a model disabled on release appears once it qualifies, and a retired one stays
disabled. OpenRouter has no lab catalog, so the sync judges its saved models
without one (`PLAYGROUND_RULE_ONLY_PROVIDERS`). A chat default that stops qualifying is then replaced by the first
provider's playground default (`_replace_unoffered_chat_default`). Craft's fallback
uses the same default, and `llm/factory.py:llm_from_provider` refuses a model on Onyx's
keys the rule does not offer. Cloud is unchanged.

**Router models.** A `ModelConfiguration` with `is_router` (for example
`openrouter/auto`) has no price. `LitellmLLM._routed_model` reads the model the
router served, and `_track_llm_cost` prices that model. An admin cost override
on the router row still wins.

**Decision Models.** A decision model answers typed questions (predicate,
choice, score) with probabilities, through
`llm/decisions/client.py:DecisionClient`, not through LiteLLM. Decision
providers (the `DecisionProvider` enum in `llm/decisions/models.py`) save
through `db/llm.py:upsert_decision_provider`, which creates or edits only
decision rows. As on every other row, each listed model keeps a row with the
DECISION capability and its admin name (`display_names`), and `is_enabled` is
its selection: deselecting disables a model and never deletes it. It applies the save's `default_changes` in the same
transaction. On the web,
`web/src/sections/modals/languageModels/DecisionProviderModal.tsx` is the
standard provider modal (`ModalWrapper` with `purpose="decision"`). Its form
selects models with `is_enabled`, and `submitProvider` sends every listed model and the selection
to the decision API through `decisionProviderRequests`. For OpenRouter and Vercel
AI Gateway it lists the decision models from the vendor's catalog
(`server/manage/llm/api.py:_decision_provider_catalog`). Model discovery
(`sync_model_configurations`) writes to chat rows only and never adds a
decision-only model to one. The SEARCH_SELECTION role takes a chat or a
decision model (`db/llm.py:ROLE_REQUIREMENTS`). For a decision-only model,
`llm/factory.py:get_search_selection_decision_client` builds the client search
uses, and `get_search_selection_llm` returns the fallback LLM. The admin test
endpoints also build decision clients, to check credentials. A Zoom provider signs
each decision request with a fresh token from its own key and secret
(`llm/decisions/factory.py:build_decision_client`).

**Voice models.** A voice model is a `model_configuration` with an `STT` or
`TTS` flow on a voice row or a merged home row. An admin selects it with
`is_enabled` in the provider's modal, and the STT and TTS defaults are `model_role` rows that
`/admin/llm/defaults` sets. `llm/model_catalog.py:VOICE_MODEL_CATALOG` lists
each type's voice models for the well-known descriptors. `azure_speech` and
`elevenlabs` serve only voice. The admin listing shows voice rows, and
`db/llm.py:voice_provider_clause` keeps them out of every other listing.
`server/manage/llm/utils.py:filter_model_configurations` keeps voice models out
of every view except the admin ones. A `zoom_ai` row holds a key and an
encrypted `api_secret`: a decision row holds the Zoom Decisions models, and a
voice row holds the Scribe model.

---

## Contracts and traps

1. `stale-config-id-no-name-lookup` **A stale `model_configuration_id` falls
   back to the default, never to a name lookup.** Provider display names are
   not unique, so a name match can pick a different provider
   (`llm/factory.py:_resolve_provider_and_model`).
2. `access-check-matches-listing` **Keep the access check in the factory and in
   `db/llm.py` the same.** The factory passes
   `has_global_permission(user, MANAGE_LLMS)` as `can_manage_llms`. A mismatch
   with the listing endpoints shows a model in the picker that silently
   resolves to the default model.
3. `request-policy-merges-last` **The request policy merges last.**
   `llm/factory.py:get_llm` calls `policy_fn` with the provider that serves
   the call and applies the returned headers and model kwargs after every
   other source, so incognito retention suppression wins. A new
   merge step must come before it.
4. `retry-before-first-chunk` **Retry only before the first chunk.**
   `llm/multi_llm.py:LitellmLLM.stream_raw` retries the transient LiteLLM errors while
   `yielded_any` is false, up to `1 + LLM_FIRST_CHUNK_MAX_RETRIES` attempts. A
   rate limit (HTTP 429, raw or mapped to `LLMRateLimitError` by `_completion`)
   retries too, after the provider's Retry-After (seconds or a date) or a
   doubling backoff (`_rate_limit_backoff_s`, at most 30 s). A cancel or the
   generation deadline ends the wait. A 429 for an exhausted quota does not
   retry. A retry after content would duplicate output, and the tool calls of
   a step come only in its chunks. The boundary is the first
   chunk, even a role-only one.
5. `context-limit-error-type` **A context overflow must raise
   `LLMContextLimitError`.** `llm/multi_llm.py:_provider_scope` maps LiteLLM's
   `ContextWindowExceededError` to it, and timeouts and rate limits to
   `LLMTimeoutError` and `LLMRateLimitError`, for `invoke` and `stream`. When
   no content has streamed, `agents/runtime.py` catches
   `LLMContextLimitError`, compacts the history and generates once more. A
   path that raises another type ends the turn without that recovery.
6. `tool-call-deltas-by-index` **Accumulate tool-call deltas by `index`.** A raw
   chunk carries fragments: the first one for an index has the id and name,
   later ones only argument text. Use
   `llm/model_response.py:MessageAccumulator` or
   `ee/onyx/server/gateway/stream_bridge.py:merge_tool_call_delta`. On the
   event layer, execute a call only after `ToolCallEndEvent`.
7. `raw-caller-owns-span` **A raw-layer caller owns the span and its
   `LLMFlow`.** `invoke` and `stream` open a span tagged from
   `GenerationContext.flow`. Without a flow, the span is `UNTAGGED_INVOKE` or
   `UNTAGGED_STREAM`. `invoke_raw` and `stream_raw` open none
   ([[observability]]).
8. `provider-api-mask-and-invalidate` **A provider API path masks, restores and
   invalidates.** Every provider view in `server/manage/llm/api.py` passes
   through `_mask_provider_credentials`. On update,
   `_restore_masked_custom_config_values` turns a masked value back into the
   stored one; a path without it saves the mask as the credential. Every write
   calls `server/manage/llm/provider_cache.py:invalidate_provider_listing_cache`,
   because the non-admin listings are cached per tenant and group set. Writes
   outside this API call it too, such as the persona API (the listing includes
   each agent's default model) and the Community downgrade. Search for
   `invalidate_provider_listing_cache` to find every caller.
9. `personal-default-string-format` **Deleting a provider clears personal
   defaults by string match.** `UserPreferences.default_model` stores
   `<display name>__<provider type>__<model>`. `db/llm.py:remove_llm_provider`
   clears matching values, and for a nameless provider it matches both the
   empty name and the provider id. A new writer of that string must use the
   same format.
10. `image-models-hidden-from-list` **Image-only models are left out of
    provider listings by default.** The admin provider list hides every
    provider's image-only models unless the caller passes
    `include_image_gen=true` (also on `GET /provider/{id}`); image models then
    carry `supports_image_generation`, and the list adds
    `default_image_generation`. A client that syncs providers, such as the
    Terraform provider, must pass it, or it reads those rows as deleted. The
    chat-side listings drop a provider with no chat or vision model, such as a
    former "Image Gen - …" provider that serves one image model
    ([[image-generation]]).
11. `env-lock-every-litellm-call` **Every LiteLLM call goes through the env
    lock.** A new path that calls LiteLLM outside
    `llm/multi_llm.py:LitellmLLM._completion`
    skips `temporary_env_and_lock`. On a single-tenant deployment with
    injection on, it can then read another provider's injected secrets. Keep
    `llm_custom_config_env_injection_enabled` false on multi-tenant
    ([[multi-tenancy]]).
12. `agent-cancelled-base-exception` **`AgentCancelled` is a `BaseException`.**
    `llm/cancellation.py:AgentCancelled` bypasses `except Exception`, so a Stop
    is not handled as a model or tool error. Catch it on purpose. A broad
    `except BaseException` swallows a Stop. On cancellation, `LitellmLLM.stream`
    emits a `GenerationErrorEvent` with `stop_reason="aborted"` and records the
    partial content and usage.
13. `claude-thinking-tool-loop` **Claude thinking stays on for the whole tool
    loop.** For the Anthropic reasoning styles, `_completion` sends thinking on
    every request, so the effort setting holds across tool turns.
    `llm/litellm_singleton/monkey_patches.py:_patch_anthropic_keeps_requested_thinking`
    stops LiteLLM from dropping it on tool turns. Do not remove the patch as
    cleanup. Claude behind an OpenAI-style gateway is the exception:
    `llm/multi_llm.py:_prompt_in_tool_loop` skips reasoning there, because the
    signed thinking block cannot always be replayed.
14. `flow-rows-not-deprecated-columns` **Read defaults from `model_role`
    (`fetch_role_model`), not the deprecated columns.** `LLMProvider.default_model_name`,
    `is_default_provider`, `is_default_vision_provider` and
    `default_vision_model` are not kept in step and can hold stale values.
    `ModelConfiguration.supports_image_input` is deprecated for default
    selection (use the VISION flow), but it is still the per-model image
    override: `llm_from_provider` passes `True` when it is set, else `None`, and
    `LitellmLLM` then asks the catalog. So an admin can turn on vision for a
    model that the catalog does not know, but never turn it off. Chat image
    replay (`chat/prompt_formatting.py:prepare_model_messages`) reads the resolved
    `LLMConfig.supports_images`. Do not remove that read.
15. `openai-reasoning-items-replay` **OpenAI reasoning items are replayable
    thinking state.** A Responses API `reasoning` item (id, encrypted content,
    summary) is kept as `llm/models.py:ReasoningItemBlock` inside the message's
    `ThinkingContent.blocks`.
    `llm/model_request.py:format_provider_message` replays it as
    `reasoning_items`, which LiteLLM's responses bridge turns back into the
    item. `llm/multi_llm.py` keeps `reasoning_items` only on responses routes
    (OpenAI and Azure registry models, the `openai_responses` surface, the
    GPT-5.4+ tool-turn bridge), strips it elsewhere, and sends
    `include: ["reasoning.encrypted_content"]` with `reasoning` so replay does
    not depend on server-side storage; an item without encrypted content is
    not kept. Only the key, deployment and model that issued an item can read
    it, so when the provider rejects replayed reasoning, `_completion` retries
    the attempt once with `reasoning_items` removed from the messages.
    `agents/execution_records.py:messages_for_model` drops an item whose text
    or tool call did not survive, because the API rejects a lone item. The
    Anthropic `thinking_blocks` rule is separate: a block type needs the route
    that can read it.
16. `none-tool-choice-keeps-tools` **A typed `NONE` request keeps its tools.**
    `LitellmLLM._prepare_tools` sends the request's tool definitions with a
    `NONE` choice. (A named choice on Claude, Qwen or GLM sends only the named
    tool.) `llm/model_capabilities.py:model_supports_none_tool_choice`
    says whether the provider and model can take `NONE`: Bedrock, Bedrock
    Converse, Ollama and Ollama Chat cannot (`PROVIDERS_WITHOUT_NONE_TOOL_CHOICE`),
    and Qwen and GLM deployments can reject it. Those requests send `AUTO`. The
    agent runtime denies any call that comes back ([[core-chat-loop#stopping-tools]]).
    Decoding follows the choice that was sent (`llm/model_response.py:_provider_may_call`):
    after `AUTO`, a call written as text is recovered so the runtime can deny it,
    and call-like text that names no declared tool stays part of the answer;
    after `NONE`, all call-like text stays part of the answer.
    Only the providers that receive `AUTO` reuse the whole cached prefix on a
    final step. Claude through Anthropic, Vertex, Azure AI Foundry, OpenRouter or a proxy receives
    `NONE`, and its prompt cache counts a changed tool choice as a change to the
    messages, so the message history misses on that step. Raw calls
    (`invoke_raw`, `stream_raw`, used by the gateway) do not send `AUTO` for
    `NONE`: `_completion` omits the schemas of a `NONE` request to the providers
    in `PROVIDERS_WITHOUT_NONE_TOOL_CHOICE` and sends `NONE` to other models.
17. `one-purpose-per-row` **A row holds only the capabilities its row may
    hold.** A save that gives a model a capability outside
    `row_flow_types(provider, purpose)` fails with `VALIDATION_ERROR`, and the
    purpose never changes after creation. Only a type's merged home row mixes
    sections. A new write path that adds flows must check `row_flow_types`.
    A row that holds a voice model or a voice default cannot be limited to
    agents.
18. `claude-eager-input-streaming` **Claude streams tool input only with
    `eager_input_streaming`.** Without it, the Claude API holds a tool's input
    until it validates it, so the browser gets a visual's or a program's code
    at the end (`chat/renderer.py` streams it). `_completion` sets the field
    on every tool of a request for Claude 4.6 or later
    (`llm/model_capabilities.py:anthropic_identity_streams_tool_input_eagerly`;
    older deployments can reject it) to the Claude API, Bedrock, Vertex AI or
    Azure AI Foundry (`llm/multi_llm.py:_EAGER_INPUT_STREAMING_PROVIDERS`), and
    `llm/litellm_singleton/monkey_patches.py:_patch_anthropic_eager_input_streaming`
    stops LiteLLM from dropping it. Gateways that serve the Messages API do not
    get it, and Bedrock's Converse route drops it. The API then sends input
    that it has not validated: JSON that does not parse, or that a token
    limit cuts off, ends as a call with `argument_error`, and the model gets an
    error result.
19. `preload-litellm-before-threads` **A process that calls an LLM loads LiteLLM
    before it serves work.** Code imports LiteLLM lazily from many submodules.
    Two threads that make the first import together can deadlock, and then
    each LiteLLM import in that process fails. The API lifespan and the
    `worker_init` of each Celery worker that makes LLM calls call
    `llm/litellm_preload.py:preload_litellm`; a new such worker must too.

---

## Decisions

- **One row per section.** Chat, decision and voice providers are separate
  rows, even for one vendor and one key, so each section has its own name,
  key, access and delete. Key sharing between sections is not built.
- **Roles live in `model_role`, capabilities in `LLMModelFlow`.** `model_role`
  has one row per role, keyed by the role, so a role has at most one model.
  `LLMModelFlow` says only what a model can do, and `ROLE_REQUIREMENTS` checks
  that a role's model can do the job. A new role needs no new columns.
- **Utility designations bypass picker access.** Chat naming and search
  selection are workspace settings that run for every user. Document ACLs,
  tenant policy and the cost cap still apply.
- **Decisions use their own client.** Decision protocols return structured
  probabilities that LiteLLM does not model. Requests have a finite timeout
  and no automatic retries.

---

## Known issues

- **Unverified column width for new flow types.** The `llm_model_flow_type`
  column is `Enum(native_enum=False)` with no CHECK constraint, and its
  VARCHAR length depends on when the creating migration ran. Check the column
  width before you add a flow type with a longer name.
- **Cancellation is cooperative.** The wrapper checks the signal between
  reads, so a stalled provider holds the turn until the stall timeout.

---

## Dependencies

- [[observability]]: generation spans and `LLMFlow` tags.
- [[rate-and-usage-limits]]: the managed-key cost check and counter.
- [[authorization]]: `MANAGE_LLMS` for the group-check bypass.
- [[voice]]: the voice clients that test voice providers and list their voices.
- [[multi-tenancy]]: env injection stays off on multi-tenant deployments.

---

## Recipes

- `new-provider` **A provider.** Copy the OpenRouter entries; list them with
  `git grep -n -i openrouter backend/onyx/llm web/src/lib/languageModels`. The
  name enum is `llm/constants.py:LlmProviderNames`, and the web registry of
  modals is `web/src/lib/languageModels/constants.ts`. Add header handling to
  `_build_provider_extra_headers` or `PROVIDERS_WITH_SPECIAL_API_KEY_HANDLING`
  if it needs it. Add a model-discovery endpoint in `server/manage/llm/api.py`
  if it can list models. Copy `web/src/sections/modals/languageModels/OpenRouterModal.tsx` for the admin
  modal; list
  the modals with `ls web/src/sections/modals/languageModels/`.
- `new-task-designation` **A model role.** Add the `ModelRole` value and its
  `ROLE_REQUIREMENTS` entry. If the name is longer than the `model_role.role`
  column, add a new migration that widens it; never edit a migration that has
  shipped. Write the factory with an explicit
  empty-role behaviour, and add the role to `_ENABLED_ROLES` only if its
  picker lists selected models (chat, voice and image models). Copy CHAT_NAMING:
  `git grep -n ModelRole.CHAT_NAMING backend/onyx` lists its writer, factory
  and admin route.
- `new-call-site` **An LLM call site.** Copy a `get_default_utility_llm` caller; list them with
  `git grep -n get_default_utility_llm backend/onyx`. Set
  `GenerationContext.flow`, or open `llm_generation_span` around a raw call
  ([[#raw-caller-owns-span]]). Run the cost check if the call can use a managed
  key ([[rate-and-usage-limits]]).
- `investigate-different-model` **Investigate "the chat used a different model".** Look for the factory's
  fallback warnings in the API server log: a missing
  `model_configuration_id` and a failed access check each log a warning before
  the CHAT default is used. Check the provider against the access matrix for
  that user and agent.

---

## Verification

- Unit tests: `backend/tests/unit/onyx/llm/` and
  `backend/tests/unit/onyx/server/manage/llm/`.
- Integration tests: `backend/tests/integration/tests/llm_provider/`.
- Playwright: the provider setup and decision model specs in
  `web/tests/e2e/admin/`.
- By hand: add a provider and run the test call. Set it as default and send a
  chat message. Restrict it to a group the user is not in and confirm that the
  chat answers with the default model.

### Strict OpenAI tool schemas

Tool authors opt into enforcement with `ToolDefinition.strict`. They supply
closed schemas with all properties required and nullable defaulted arguments.
`tools/interface.py:tool_definition_from_arguments` with `strict=True` makes
such a schema from the tool's argument model, and `parse_tool_arguments` reads
null for a defaulted argument as its default when the argument's type does not
accept null. The LLM response parser does not
change nulls or remove arguments. MCP and custom OpenAPI tools do not opt in,
and their schemas remain unchanged.

The shared invoke/stream paths enable strict flags only for direct OpenAI requests
to catalogued, non-fine-tuned models with function-calling support. The adapter
checks the effective endpoint under the per-attempt environment lock. Other
destinations omit the flags. Raw gateway calls preserve caller-supplied flags.
A strict-schema rejection retries with enforcement disabled and the same schemas
and other request options. Fine-tunes are excluded because parallel calls can
disable enforcement.

Verification: `backend/tests/unit/onyx/llm/test_strict_tools_http.py` exercises
the real LiteLLM Responses bridge with mocked HTTP, including mixed external
tools, endpoint gates, streaming, and rejection fallback. Tool execution tests
verify that missing and null defaulted inputs produce the same behavior.
