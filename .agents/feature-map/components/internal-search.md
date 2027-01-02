# Internal Search

> The `internal_search` tool: it expands a query into parallel lanes over the
> document index and federated sources, fuses them, and has an LLM select and
> expand the best sections. The `/search` API and the EE Search page reuse it.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. EE adds post-query chunk censoring and the Search page.

---

## User experience

- **A chat user** asks a question and the assistant decides to search. The UI
  shows the queries that ran, which can differ from what the user typed. It then
  shows document cards and a streamed answer with numbered citations that open
  those documents.
- When the question names a source ("in Zendesk") or a time ("last quarter"),
  the search narrows to it and the UI shows a filter note. An admin can turn
  this detection off in the chat preferences; the search then uses only the
  filters that were picked. Filters the user picks in chat apply as an outer
  limit. A user who deselects every source gets
  an empty result, not an unfiltered one.
- A user who asks for a document set they cannot see gets an
  insufficient-permissions error, not a silent fallback.
- **An API caller** sends `POST /search` and gets the selected, expanded
  sections with no LLM answer. It is for programmatic callers such as the
  onyx-cli and the Craft sandbox. `POST /search/raw` returns the top sections
  in retrieval order with up to `context_chunks` neighboring chunks, and makes
  no LLM call. It is for callers that rank results themselves, such as the
  MCP tool's `retrieval_only` mode.
- **An EE user** on the Search page gets ranked documents and the LLM's picks.
  If selection fails, the page still shows the documents.
- When no connector, federated connector, user file or indexed published file
  exists, or the vector DB is off, the model is not offered the tool.
- **Published files.** A file that the model published in one of the user's
  chats shows in that user's unscoped searches, with source `chat_artifact`,
  and its citation opens the file's artifact link. Other users, agents with
  knowledge and project chats never find it
  ([[file-store-and-user-files]] "Published file text and search").
  In a sandbox chat, `library_search` searches the user's published files,
  and the artifacts that are shared with the user
  ([[hosted-pages#shared-page-search-and-read-only]]), through the same
  retrieval ([[code-execution]]).

---

## Scope

This component owns `SearchTool`, the retrieval pipeline that turns filters
into one index query per lane, the secondary LLM flows for query expansion,
source and time scope, selection and relevance, the `/search` API, the admin
document search, and the EE Search page backend.

Its neighbours own:
- [[document-index]]: the index queries (`hybrid_retrieval`,
  `keyword_retrieval`, `id_based_retrieval`) and how `IndexFilters` compiles.
- [[access-control]]: how the ACL and the cc-pair access filter are built,
  and what EE censoring removes.
- [[federated-search]]: the Slack lane's token and gate rules, and the
  federated registry.
- [[citations]]: numbering and the document JSON format.
- [[tools-framework]]: tool construction, the `ToolContext` and citation
  ranges.
- [[core-chat-loop]]: the chat agent keeps the turn's search planning state
  between steps.
- [[projects]]: which project and agent files go inline and which go through
  this search.

---

## Architecture

```
SearchTool._run -> SearchTool.search
  one DB session: ACL filters, document-set check, search settings,
  federated registry, Slack token prefetch            close prefetch session
  -> _expand_queries_and_decide_scope (parallel)
       semantic_query_rephrase, keyword_query_expansion   query_expansion.py
       decide_search_scope                                source_filter.py
       decide_time_filter                                 time_filter.py
  -> lanes in parallel, one per deduplicated query:
       _run_search_for_query -> search_pipeline -> search_chunks
       + at most one _run_slack_search lane              [[federated-search]]
  -> weighted_reciprocal_rank_fusion -> merge_individual_chunks (num_hits cap)
  -> _trim_sections_by_tokens
     -> select_sections_for_expansion (one LLM call, a second one if it fails)
  -> expand_section_with_context per section (parallel)
  -> merge_overlapping_sections -> convert_inference_sections_to_llm_string
```

The module docstring of `SearchTool` gives the authors' five-step design. Read
it first.

**Prefetch, then parallel work.** `search` reads the settings and access filters
in one short database session. The lane workers use plain objects. Do not pass
an ORM object or a session into a lane. `PersonaSearchInfo`
(`context/search/models.py`) is the detached snapshot of the agent's document
sets, start date, attached documents and hierarchy nodes. Chat builds it in
`db/tools.py:capture_persona_tool_configuration`, and the `/search` API builds
its own. The prefetched embedding model carries a key for its search settings and provider configuration.
Workers use that key and the query text to reuse a vector from the tenant cache.
Each search still runs retrieval with its current filters. Content-free turns
skip the embedding cache.

**Lanes and weights.** A call runs at most `MAX_QUERIES_PER_CALL` (3) of the
model's queries; `SearchTool._run` drops the rest with a log warning, and the
tool definition states the limit. The rephrased semantic query, the model's
own queries, the user's original message and the keyword queries each get a lane and an RRF
weight (`tools/tool_implementations/search/constants.py`). Keyword lanes use a
low `hybrid_alpha`. A `hybrid_alpha` of exactly 0 skips embedding and runs pure
keyword retrieval in `context/search/retrieval/search_runner.py:search_chunks`.
In chat, each lane first passes a size check in `SearchTool._run_search_for_query`.
ASCII text up to 512 characters runs at once. Text up to 8,192 characters runs
only if the index analyzer (`DocumentIndex.count_keyword_terms`) finds at most
1,000 terms and 500 distinct terms. Longer text is skipped, and other lanes do
not wait for the check. Raw search skips the check.
When the index rejects a lane for exceeding its clause limit
(`document_index/opensearch/client.py:is_clause_limit_error`), fusion drops that
lane and its weight. Other errors still fail the call, and a call whose every lane
exceeds the limit returns a tool error.

**Filters live in the index query.** For index lanes, source, document set,
time, ACL, cc-pair access, project or agent scope and the personal index
exclusion set (`excluded_document_ids`) compile into one
`IndexFilters` in `context/search/pipeline.py:_build_index_filters`. Nothing
filters results afterwards except EE censoring and the personal index
re-check (`backend/onyx/access/access.py:censor_chunks_for_user`). The tool
result carries the re-check's notices in the model note and in
`SearchDocsResponse.recheck_notices`, which the renderer streams in
`SearchToolFilterDelta.recheck_notices`. The Slack lane gets none of these
filters.

**No cross-encoder.** The selection step replaces one. One LLM call sees all
candidate sections together, so it can compare across documents. `RerankingModel` exists in
`natural_language_processing/search_nlp_models.py`, but only the unused
`warm_up_cross_encoder` builds one.

**Decision-model selection.** When the SEARCH_SELECTION default is a
decision-only model, `SearchTool._resolve_decision_client` builds a
`DecisionClient` (`llm/factory.py:get_search_selection_decision_client`), and
`selection_llm` falls back to the primary model. `_select_with_decision_model`
ranks up to `RERANK_POOL_SIZE` fused sections in one decision call
(`backend/onyx/secondary_llm_flows/decision_rerank_expansion.py`, flow
`SEARCH_SECTION_RERANK`) and expands the top fused sections speculatively
meanwhile. `search_utils.expand_section_with_context` asks the decision model
for the expansion level (`SEARCH_CONTEXT_EXPANSION_DECISION`) and falls back to
`selection_llm` when that call fails. A failed ranking call uses LLM selection.
Turns that must not persist content (incognito) skip the decision client,
which has no request policy. A chat model as the default uses LLM selection.

**Three model clients.** Query expansion, scope and time decisions, and Slack
query processing use the agent's primary model. LLM selection and relevance
classification use `selection_llm`, which resolves lazily from the
SEARCH_SELECTION default after retrieval returns sections. If that fails or
is unset, it uses the primary model. When the selection call fails or gives no
usable answer, the primary model gets one try if its cost limit allows it, in
the rest of the same time limit, and then also classifies (`retry_llm` of
`backend/onyx/secondary_llm_flows/document_filter.py:select_sections_for_expansion`).
Without that try, or when it fails too, the first sections stay. Chat checks the
primary provider's cost limit at turn start (`chat/process_message.py`). The tool checks it itself,
once per call, only when a `/search` caller skipped that check
(`primary_llm_cost_checked`). The Slack lane shares that check, and a failure
skips only that lane. When a separate selection
model is in use, `secondary_llm_flows/search_prompt_budget.py` trims candidates
until the prompt fits that model's limits ([[llm-providers]]).

**Scope within a turn.** The workspace setting `auto_detect_search_filters`
gates both the scope and the time decision. Chat and the `/search` API read it
and pass it to `SearchTool` as `auto_detect_filters`. The tool keeps no state
between calls. It reads the turn's planning state from
`ToolContext.search_context`
(`tools/tool_implementations/search/models.py:SearchContext`) and returns its
new decisions as `SearchPlanningResult` in the result metadata. A
`retrieval_only` call reads an empty `SearchContext` instead, so it searches
the query as written. After each step,
`chat/agent.py:ChatFeature._after_step` folds them with
`tools/tool_implementations/search/search_tool.py:update_search_context`, in
model-call order. Each completed search adds a `SearchCycle`, also one with no
hits; an error or an empty source selection adds none. The next call's scope
decision reads those cycles, so a "check A, then B" request advances to the next
unsearched source. `_build_scope_note` tells the model which sources and queries
ran. In chat only, after a step that called `internal_search` (also one that
failed), `ChatFeature._tool_context` sets `skip_search_query_expansion`. A repeat
search then makes no rephrase or keyword-expansion LLM call and uses the
model's own queries. The one exception: when the call advances to a source not
yet searched, it reuses the turn's `SearchContext.cached_expansion`. Selection
and expansion run whatever the flag's value. A change to this flag changes the
LLM cost of every multi-search chat turn.

**Other entry points.** `server/features/search/api.py` builds a `SearchTool`
for `/search` and `/search/raw` and calls `SearchTool.search` outside the chat
runtime, with its own trace and tool span. It builds the tool in a short session
and closes it before the search starts, so no request transaction stays open
during the LLM, embedding and index calls. `ee/onyx/search/process_search_query.py`
calls `search_pipeline` directly, with its own expansion and section target,
and is the only caller of `FORCED_DOCUMENT_SET_NAMES` scope
(`context/search/forced_document_set.py`). It reads the search settings, access
filters, federated sources and forced scope in one short session and passes them
to `search_pipeline` as prefetched data, so expansion, retrieval and LLM
selection hold no database connection. `backend/onyx/server/query_and_chat/query_backend.py:admin_search`
calls the index directly for admin document inspection.

---

## Contracts and traps

1. `access-from-user-only` **Document access depends only on the `user` passed
   to `SearchTool`.** `tools/tool_implementations/search/search_tool.py:SearchTool.search` always calls
   `context/search/preprocessing/access_filters.py:build_access_filters_for_user`. No
   flag skips it. A caller that needs a narrower scope passes a narrower user.
   The Slack bot passes the anonymous user for replies that are not a DM or
   ephemeral (`onyxbot/slack/handlers/handle_regular_answer.py`). Do not add a
   skip flag ([[access-control]], [[slack-bot]]).
2. `document-set-access-checks` **Three document-set access checks exist.** Each
   calls `backend/onyx/db/document_set.py:filter_document_set_names_by_user_access` on
   user-supplied names, and
   each skips anonymous users. `chat/process_message.py:_load_session` rejects
   a chat turn before it starts. `SearchTool.search` makes the same check for
   every caller of the tool; in chat, its error becomes a tool result, not a
   user error ([[tools-framework#run-errors-become-results]]).
   `ee/onyx/search/process_search_query.py:stream_search_query` makes it in its
   prefetch session for the EE Search page. Both call `search_pipeline` with
   prefetched ACL filters and no `db_session`, so the check in
   `context/search/pipeline.py:_build_index_filters` runs only for a caller
   that passes a session. Keep the last two. Removing either lets a user
   narrow the search to a document set that the user cannot view.
   On an agent with its own knowledge, the request's sets only narrow it:
   `_build_index_filters` puts them in the AND clause `forced_document_set`,
   not in the OR-ed knowledge scope (`document_index/FILTER_SEMANTICS.md`).
3. `slack-lane-unfiltered` **The Slack lane gets none of the index filters.**
   `tools/tool_implementations/search/search_tool.py:SearchTool._run_slack_search` gets no `effective_filters`, so time,
   document-set and agent filters do not limit Slack results. The token decides
   what comes back ([[federated-search#slack-results-have-no-acl]]).
   Federated sources cannot apply tags, so a search with tag filters skips the
   Slack lane and all federated retrieval (`SearchTool.run` and
   `context/search/retrieval/search_runner.py:search_chunks`).
4. `llm-and-rich-responses-differ` **The result `content` and `details` serve
   different readers.** The model reads the trimmed, cited string in `content`.
   `SearchDocsResponse.search_docs` holds every top section before selection.
   `displayed_docs` holds only the selected ones; `None` means all, and an empty
   list means none. Do not feed `details` fields back into the prompt.
   `SearchTool._build_search_result` reads, with one file record query, the
   records of the shown results' `SearchDoc.file_id` (which
   `populate_file_ids_on_sections` fills): connector files that the file store
   still has. `SearchDoc.file_id` stays on every document. The model's string
   names a shown result's file, with its excerpt, only in a sandbox chat: it
   passes `file_names` to `convert_inference_sections_to_llm_string`. In a sandbox chat,
   `ToolContext.sandbox_search_files` offers the shown results' files (at most
   `SEARCH_FILE_MAX_BYTES`) to the turn's copy into the VM, and the result
   gives the path in attachments/search/ that the copy returns
   (`SEARCH_FILE_GUIDANCE`, [[code-execution]]); that file can be missing
   when the model reads it, because the copy can still run or can skip it
   (no access, over a limit or the cap, a failed write, or no response from
   the VM), so the guidance tells the model to try again or search again.
   A chat without a sandbox names no files.
   Other results and the search API show
   `combined_content`. The saved result
   (`chat/response.py:_saved_message`) drops `search_docs` and the planning
   metadata. The `ToolCall` row keeps the selected documents, so replay and
   later turns cannot see the candidates before selection.
5. `empty-source-list-searches-nothing` **An empty source list means "search
   nothing".** `tools/tool_implementations/search/search_tool.py:SearchTool.search` returns an empty response when
   `user_selected_filters.source_type == []`, outside project-only search.
   `None` means no source filter. Do not normalize one into the other.
6. `start-date-is-a-floor` **The agent's `search_start_date` is a floor.**
   `context/search/pipeline.py:_build_index_filters` takes the later of it and any caller start date. An
   inferred time window (`context/search/models.py:TimeFilter.apply_to`) can
   only narrow a selected range. When the inferred window does not overlap the
   selected range, it is dropped and the selected range applies unchanged. Do
   not change this to an empty result.
7. `scope-and-time-cache-differently` **Scope and time decisions cache
   differently, and only between steps.** In
   `tools/tool_implementations/search/search_tool.py:SearchTool._expand_queries_and_decide_scope`,
   the time decision runs until a step records one
   (`SearchContext.time_filter_computed`). The scope decision latches only when
   it finds no source directive (`SearchContext.scope_decision_settled`). A
   source list makes the next call decide again. Parallel searches in one step
   read the same state and each decide; `update_search_context` keeps the first
   time decision and the last new `cached_expansion` in model-call order, and
   counts merged calls once.
8. `weights-parallel-to-lanes` **Keep `search_weights` parallel to
   `search_functions`.** A new lane must append to both lists in the same order.
   `tools/tool_implementations/search/search_utils.py:weighted_reciprocal_rank_fusion`
   pairs them by position. A missing weight raises, and a weight in the wrong
   position gives that weight to another lane.
9. `ranking-changes-need-eval` **Lane weights, prompts and RRF need an eval, not
   only a unit test.** A weight change alters which documents reach selection.
   Prompts in `secondary_llm_flows/` change quality silently. The load-test
   mock (`tools/loadtest/mock_llm/search_workload.py:helper_kind`) recognizes
   the selection, classification, scope and time prompts by their first words,
   and the expansion prompts by phrases in their system prompts. A change to
   those words breaks the mock; `tools/loadtest/tests/test_mock_llm.py` checks
   it.
10. `inferred-scope-keeps-user-files` **Inferred scope keeps user files.** When
    project or agent files need retrieval, an inferred source scope adds
    `USER_FILE` unless the user's own filter excludes it
    (`tools/tool_implementations/search/search_tool.py:SearchTool.search`). Project-only searches
    ignore user filters.
11. `owner-only-sources-need-no-filter` **Owner-only sources need no search
    filter.** User files and published files (`CHAT_ARTIFACT`) carry their
    owner's email in the ACL and no knowledge-scope fields, so an unscoped
    search finds them through the ACL, and a knowledge-scoped search never
    does (`document_index/FILTER_SEMANTICS.md`, "Owner-only sources"). A new
    private source must follow the same rule, not add a filter to
    `document_index/opensearch/search.py:DocumentQuery._get_search_filters`.
12. `retrieval-only-makes-no-model-calls` **`retrieval_only` makes no LLM call.**
    `tools/tool_implementations/search/search_tool.py:SearchTool.search` skips
    query expansion, scope and time detection, and the Slack lane, and returns
    the top sections before the selection model resolves.
    It adds `retrieval_context_chunks` neighbors with
    `tools/tool_implementations/search/search_utils.py:expand_section_with_neighbors`,
    which reads them from the index and classifies nothing. `/search/raw` is
    its only API entry point and runs no LLM cost, model spend or token budget
    check. A new model call in `search` must check `retrieval_only`, or it adds
    cost that callers chose to avoid.

---

## Known issues

- **Saved tool-call arguments keep the model's original queries.** The UI, also
  after a reload, shows the expanded queries from the saved result. The
  `ToolCall` row arguments and the model's history keep what the model wrote.
- **Context expansion never drops a selected section.** A `NOT_RELEVANT`
  classification makes `expand_section_with_context` return `None`, and
  `expand_section_safe` then keeps the original section.
- **The EE Search page has no automatic scope or time detection.** It also
  returns no Slack results ([[federated-search]]).

---

## Dependencies

- [[document-index]]: runs the queries this component builds.
- [[access-control]]: builds the ACL that every index lane uses.
- [[federated-search]]: supplies the Slack lane rules and the registry.
- [[tools-framework]]: constructs `SearchTool` and supplies the `ToolContext`
  with the planning state and citation start.
- [[agent-runtime]]: merges repeated calls in one step into one search.
- [[llm-providers]]: resolves the SEARCH_SELECTION default.
- [[chat-persistence]]: the record mode that decides whether a turn persists
  content.
- [[projects]]: decides when project and agent files go through search.
- [[observability]]: the `/search` API opens its own trace and tool span,
  because it does not pass through the chat loop.

---

## Recipes

- `new-filter-field` **Add a filter field.** Copy how `document_set` flows: add the field to
  `BaseFilters` and `IndexFilters` (`context/search/models.py`), compile it in
  `_build_index_filters`. List the current fields with
  `git grep -n "class BaseFilters" -A30 backend/onyx/context/search/models.py`.
  Decide whether the Slack lane should honour it ([[#slack-lane-unfiltered]]).
- `new-lane` **Add a lane.** Copy the keyword lane in `SearchTool.search`: append to
  `search_functions` and `search_weights` together
  ([[#weights-parallel-to-lanes]]), add its weight to
  `tools/tool_implementations/search/constants.py`, and run a retrieval eval.
- `document-not-found` **Investigate "search did not find my document".** Ask the same question and
  read the filter note: a source or time scope the model inferred can exclude
  the document. Then search for it in the admin document search. It runs one
  keyword query with the admin's ACL, no LLM step, and shows hidden documents. If it shows there, the cause is scope, selection or the user's
  ACL ([[access-control]]). If not, check that its pair indexed it
  ([[cc-pairs-and-creds]]).

---

## Verification

- Unit tests: `backend/tests/unit/onyx/tools/tool_implementations/search/` and
  the search tool tests in `backend/tests/unit/onyx/tools/`.
- Integration: `backend/tests/integration/tests/search/`.
- Load-test mock: `tools/loadtest/tests/` checks that the mock still
  recognizes the search prompts.
- By hand, ask a question that forces a search. Then ask for one source by
  name. The filter note must show that source, and no document from another
  source may appear.
