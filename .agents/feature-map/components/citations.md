# Citations

> The chain that turns a retrieved document into a numbered marker the model
> emits, and turns that marker back into a clickable source in the UI. A break at
> any point in the tools, prompt, stream parser, database or renderer fails
> without an error.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

When the assistant answers from search results, numbered markers such as `[1]`
appear in the text as it streams. Hovering a marker shows a source card with
the title, source and a snippet. Clicking it opens the document's link, or,
for an uploaded file without a link, a preview in its own tab of the chat's
right panel ([[chat-frontend]]), or a modal where the page has no right panel. The "Sources" button under the message opens and closes the
sources panel, which lists the documents the message cites, then the other
documents it found, with a search and source and time filters. A reloaded chat shows the same numbers pointing to
the same documents. A temporary (incognito) chat saves citations like an
ordinary chat unless it records usage only (`db/enums.py:IncognitoRecordMode`);
a usage-only chat saves none.

A caller can turn citations off (`include_citations=False`), for example a
public bot. The answer then has no markers.

When the chain breaks, the user sees no error. The marker disappears, and the
answer looks as if it never cited that source
([[#unresolved-citation-silent]]).

---

## Scope

This component owns citation numbering, the stream parser that turns markers
into links, the helpers that register tool results with the parser, and the
rules that connect them. It has no endpoints or tables of its own.

Its neighbours own the parts it passes through:
- [[tools-framework]]: gives each tool call in a step its call index.
- [[context-assembly]]: places the citation guidance in the prompt.
- [[streaming-protocol]]: the `CitationInfo` packet.
- [[chat-persistence]]: `ChatMessage.citations` and the `SearchDoc` links.
- [[chat-frontend]]: the message view that hosts link resolution and the
  "Sources" toolbar tag.

---

## Architecture

```
search tool returns InferenceSections               [[internal-search]], [[web-search]]
  -> convert_inference_sections_to_llm_string       numbers each unique document_id from the
                                                    call's start number; returns the JSON
                                                    for the model + {number: document_id}
  -> ChatFeature._update_tool_context                 registers the numbers after the step
                                                    (chat/agent.py, via tool_result_sources;
                                                    history numbers via message_citation_sources)
  -> ChatFeature._prepare_step                        copies all numbers into the next step's
                                                    ChatMessageMetadata.sources
  -> reminder message teaches "[1]" syntax          chat/prompt_utils.py:build_chat_reminder
  -> model emits "[1]", "[1, 3]", "[[4]]", "【1】"
  -> ResponsePresenter.consume (MessageStartEvent)  chat/presentation.py; one MessageRenderer per
                                                    step, from message_presentation/message_documents
  -> MessageRenderer._content -> process_token      chat/renderer.py; maps number -> SearchDoc,
                                                    rewrites the marker as a link, emits CitationInfo
  -> chat/persistence.py -> project_response        re-renders the run snapshot for the emitted set
  -> chat/history_store.py -> save_chat_response_to_db -> save_chat_turn
                                                    stores {number: SearchDoc.id} for emitted numbers
  -> handleCitationPacket -> MemoizedAnchor (web)   {number: document_id} -> displayed doc
  -> replay_response                                re-renders the saved text on reload
```

`backend/onyx/chat/README.md` gives the prompt-design reasons for the document
format and the reminder placement.

**Numbering.** `chat/agent.py:ChatFeature` owns the prompt's number space. It
seeds its processor with the sources of every earlier message in history, so
numbers stay unique across turns. Each step passes
`ToolContext.next_citation_num`, and each citeable tool starts at
`next_citation_num + CITATIONS_PER_TOOL_CALL * invocation.call_index`
(`tools/interface.py:CITATIONS_PER_TOOL_CALL`). The call index is the call's
position in the step (`agents/tool_execution.py:ToolBatch`), so parallel
searches never share a number. One exception: `ToolBatch` can merge same-tool
calls with compatible arguments into one execution (tools that set
`merge_list_argument`, such as search, web search and `open_url`). That
execution numbers from the first call's block, and every call in the group
shares its result and numbers. The numbered documents come from the expanded
queries that ran. Saved history keeps only the model's own arguments, not
those queries ([[chat-persistence]]).
Project files reuse the number they had earlier in the session, by file ID;
new files take unused numbers
(`chat/citation_utils.py:build_context_file_citation_mapping`). When project
files are inline or searched, `chat/prompt_utils.py:build_chat_prompt` turns
on citation guidance from the first step. `open_url` does not always take a
new number: `OpenURLTool` reuses the number that a URL already has in
`ToolContext.citation_mapping`. `ChatFeature._tool_context` is a snapshot from the
end of the previous step, so this reuse works only across steps. Two tools in
one step that return the same document give it two numbers.

**Web rendering.** Inline links resolve through
`web/src/lib/timeline/chat/hooks/packetProcessor.ts:handleCitationPacket`,
which builds `citationMap`.
`web/src/lib/timeline/chat/message/messageComponents/AgentMessage.tsx` merges it with
`chatState.citations` as `mergedCitations` and passes the map to
`MemoizedAnchor`. `app/app/services/packetUtils.ts:getCitations` feeds only the
sources panel (`web/src/sections/chat/SourcesPanel.tsx`). The Sources button
under an answer
(`web/src/lib/timeline/chat/message/messageComponents/MessageToolbar.tsx`)
lists the cited documents it finds in the processor's `documentMap`, which
`handleDocumentPacket` fills from the steps' document packets and from the
answer's `final_documents`, so a document cited from an agent's result is
listed too.

**Two processors, two mappings.** The `ChatFeature` processor holds every number
the model could cite and puts the numbers that are new to the run into the
next step's `ChatMessageMetadata.sources` before the step runs. `chat/presentation.py:ResponsePresenter` builds a new
`chat/renderer.py:MessageRenderer` for each step from that metadata and the
documents of the run's earlier steps ([[#step-documents-are-new-only]]), so
the display mapping is fixed for the step. The renderer records only the
`CitationInfo` it emitted. At save, `chat/presentation.py:project_response`
rebuilds the full mapping and re-renders the snapshot to get the emitted set.
The emitted set comes from the answer step only, or from the last rendered
answer-mode step when the run did not complete (a cancelled turn keeps its
partial text). Citations in text before a tool call stream live but are not in
`ChatMessage.citations`. `db/chat_response.py:save_chat_response_to_db` passes
both to `save_chat_turn`.

**Reload.** For a message with an execution record,
`server/query_and_chat/session_loading.py:translate_assistant_message_to_packets`
calls `chat/presentation.py:replay_response`. It re-renders every saved step
with the saved `MessageRendering.citation_documents` and the documents from
`db/chat_response.py:read_response_replay_data` (`ChatMessage.search_docs` and
the tool calls' search docs). It does not read `ChatMessage.citations`. That
column feeds `ChatMessageDetail.citations`, which the web merges as
`chatState.citations`, and the replay of older messages with no execution record.
On the next turn, `chat/response.py:restore_response_sources` puts the saved
numbers back on history messages before the agent reads them.

**Modes.** `CitationMode.HYPERLINK` is the default. `REMOVE` strips markers when
a request sets `include_citations=False`, for example a public bot.
`KEEP_MARKERS` keeps raw markers for the research agent's intermediate reports
(`deep_research/research_agent.py`, and `chat/presentation.py:message_presentation`
for their display). `KEEP_MARKERS` emits no `CitationInfo`, but a report still
lists the sources it cites in `IntermediateReportCitedDocs`
(`chat/renderer.py:MessageRenderer.finish`).
`chat/citation_utils.py:collapse_citations` renumbers those markers when
`deep_research/agent.py` merges the reports. Chat, research and deep research
also use `remap_received_citations` before accepting background results.
It preserves input identities and gives the received text and next answer the same source numbers.
In `REMOVE` mode,
`MessageRenderer.complete` does not re-send unrendered final text, so an answer
of only markers stays empty.

---

## Contracts and traps

1. `unresolved-citation-silent` **An unresolved citation renders as nothing,
   not as an error.**
   `web/src/lib/timeline/chat/message/MemoizedTextComponents.tsx:MemoizedAnchor` returns
   an empty fragment when a number has no document. During streaming this is
   correct, because the mapping can arrive late. It also hides real bugs. If
   citations disappear, suspect the pipeline before the model.
2. `citation-info-any-order` **A client must accept `CitationInfo` before or
   after the text that uses it.** `chat/citation_processor.py:DynamicCitationProcessor.process_token`
   yields the packet before the rewritten marker, but
   `chat/renderer.py:MessageRenderer._content` sends each batch's text first
   and its `CitationInfo` after. `replay_response` keeps that order, but the
   replay of a message with no execution record sends all `CitationInfo` after
   the answer. This works only because
   `handleCitationPacket` and `getCitations` fold packets into a map in any
   order
   (`lib/timeline/chat/hooks/packetProcessor.ts:handleCitationPacket`,
   `app/app/services/packetUtils.ts:getCitations`) and the link renders as
   nothing until its number arrives ([[#unresolved-citation-silent]]). Keep
   both properties. Only `HYPERLINK` mode yields `CitationInfo`; the other
   modes save no citations.
3. `number-block-per-tool-call` **Do not share one number range across parallel
   tool calls.** Each citeable tool adds the
   `CITATIONS_PER_TOOL_CALL * invocation.call_index` offset to
   `context.next_citation_num`, as
   `tools/tool_implementations/web_search/web_search_tool.py` does. A tool
   that skips the offset gives two documents the same number, and one
   citation points at the wrong source.
4. `persist-emitted-subset` **Persist the emitted subset, with the full mapping
   to resolve it.** `db/chat_response.py:save_chat_turn` needs both. With only
   the full mapping, it stores citations the user never saw. With only the
   emitted set, it cannot find the `SearchDoc` for each number. Each new save
   path must pass both, from `chat/presentation.py:project_response`. If
   `project_response` fails to collect tool history or to render, it only logs
   the error, and the turn saves with no citations and no renderings. With
   `persist_content=False` (temporary chats), `save_chat_turn` saves no
   citations or search docs. `chat/history_store.py:RedisChatHistoryStore`
   retains citation numbers and source documents in the cached root messages.
   Incognito does not support subagents. A new save path must cover both history stores.
5. `document-key-prompt-design` **The document JSON key and field order are
   prompt design.** The key is `document`, not `citation_id`, so the model does
   not write reasoning such as "I should reference citation_id: 5". The number
   comes first because models attend most to nearby text. A change to either
   needs a citation eval, not only a unit test. The body key differs by source:
   search results use `content` with `metadata` last
   (`tools/tool_implementations/utils.py:convert_inference_sections_to_llm_string`),
   and project files use `contents`
   (`chat/prompt_utils.py:_create_context_files_message`).
   `backend/onyx/chat/README.md` shows both formats.
6. `guidance-in-reminder` **Citation guidance lives only in the reminder.**
   The reminder is the last message, where the model attends most, and the
   system prompt must stay byte-stable for the prompt cache.
   [[context-assembly#no-citation-guidance-in-system-prompt]] and
   [[context-assembly#reminder-last-head-stable]] own the rule and how the
   `{{CITATION_GUIDANCE}}` tag resolves.
7. `first-mapping-wins` **When two tools produce the same number, the first
   mapping wins.**
   `chat/citation_processor.py:DynamicCitationProcessor.update_citation_mapping`
   with `update_duplicate_keys=False` is the default for tool results in
   `chat/agent.py:ChatFeature._update_tool_context`. History answers and project
   files pass `True`, so their saved numbers win. Do not change either without
   checking the call sites.
8. `not-every-bracket-is-a-citation` **Not every bracketed number is a document
   citation.** `lib/timeline/chat/message/MemoizedTextComponents.tsx:MemoizedAnchor`
   matches a label that is exactly `[n]`, `[Dn]` or `[Qn]`. `[Qn]` is a
   deep-research sub-question link indexed by list position, not by the
   citation map.
9. `parser-regex-linear` **The parser regex must stay linear.**
   `citation_pattern` and `possible_citation_pattern`
   (`chat/citation_processor.py:DynamicCitationProcessor.__init__`) accept
   comma-separated
   digit runs and the `【】` and `［］` brackets. Do not nest unbounded
   quantifiers. The comment above `possible_citation_pattern` explains the
   exponential backtracking risk.
10. `partial-link-hidden` **`stripPartialCitations` hides a partial link at the
    end of the text.**
    `web/src/lib/timeline/chat/message/messageComponents/markdownUtils.tsx:stripPartialCitations`
    (chat answers call it directly; `processContent` calls it for the other
    renderers) strips a trailing incomplete `[[n]](url`, so a broken link does not flash
    during streaming. A citation that never completes because of a backend bug
    looks the same as one that is still streaming.
11. `code-block-markers-skipped` **A marker inside a fenced code block is not a
    citation.** `process_token` asks its
    `chat/citation_processor.py:CodeFenceTracker` whether each match
    sits in a code block, and leaves such markers as text with no
    `CitationInfo`. A change to fence tracking can turn code such as `a[1]`
    into a citation, or drop real citations after an unclosed fence.
12. `history-owns-numbers` **Saved history must bring its citation numbers
    back.** `chat/agent.py:ChatFeature` starts new numbers after the highest
    number in history. Tool results saved in the database keep
    `citation_mapping` but no documents;
    `chat/response.py:restore_response_sources` refills them, and the answer's
    sources come from its saved `MessageRendering.citation_documents`. A
    temporary chat keeps each saved result with its documents
    (`chat/models.py:serialize_incognito_message`).
    A source that a history path drops lets a later search reuse its number,
    and an old marker then points at a new document. Chat and deep research
    both read these saved sources, so a mode switch keeps the links.
13. `restored-turn-keeps-numbers` **A resumed turn takes its numbers from the
    checkpoint, not from history.** `chat/agent.py:ChatFeature.capture_state`
    saves `citation_sources` and `citation_mapping` in
    `chat/models.py:ChatFeatureState`, and `restore_state` writes them back.
    The research agents do the same with their own feature state. Put new
    citation state in that feature state, or a resumed turn reuses numbers.
14. `token-split-invariant` **The output must not depend on where tokens
    split.** `chat/citation_processor.py:DynamicCitationProcessor` holds a
    marker that later text can still change: a partial marker, `[n]` right
    after an opening bracket (it can become `[[n]]`), and a marker on an
    unfinished line that can open a code fence. The end of the stream
    (`process_token(None)`) processes what it holds. Only `REMOVE` spacing can
    differ, because it cannot take back a space that it already streamed.
    `backend/tests/unit/onyx/chat/test_citation_processor_properties.py`
    checks this.
15. `step-documents-are-new-only` **A step carries only the citations and
    documents that are new to its run.** `chat/agent.py:ChatFeature` keeps the
    gathered documents by document ID, the latest copy of each in the order
    first gathered. Each step's `ChatMessageMetadata.sources` and `.documents`,
    and so its saved `MessageRendering.citation_documents` and `.document_ids`,
    hold only the numbers and documents that the run's earlier steps do not
    carry, or a new copy of one. A reader of a step's citations or documents
    folds the steps of its run so far, in order, with
    `chat/models.py:RunDocuments.add_steps`: `ResponsePresenter.consume`,
    `_project_response_display` and `replay_response` in
    `chat/presentation.py`. `ResponsePresenter.replay` hands the replayed
    runs' documents to the live stream that continues a suspended response.
    `db/chat_subagents.py:read_agent_completions` reads the citations of every
    step up to the output's. Readers that union every message's sources, such
    as `ChatFeature` for history numbers and `_collect_tool_history`, need no
    fold. `ChatFeature._prepare_step` compares with the union of what earlier
    steps recorded, each citation number in its own copy, to find what a step
    adds. Saved steps that hold the
    whole lists give the same result. Research steps hold only new
    `ResearchMessageMetadata.sources` too (`deep_research/models.py:new_sources`),
    except the report step: the parent and the final answer read its full
    map alone.
    `backend/tests/unit/onyx/chat/test_agent.py:test_each_step_carries_only_new_documents_and_shows_them_all`,
    `test_steps_that_hold_whole_lists_show_each_document_once` and
    `backend/tests/integration/tests/chat/test_chat_gathered_documents.py`
    check this.

---

## Known issues

- **Older answers bring back no numbers.** For a message with no
  `response_status`, `chat/chat_utils.py:capture_chat_history` uses
  `_legacy_tool_messages` and a plain answer with no sources, so
  `message_citation_sources` finds nothing. A new search in a session that
  started before the agent runtime can reuse `[1]` while an older answer also
  shows `[1]` ([[#history-owns-numbers]]).

---

## Dependencies

- [[internal-search]]: produces the sections and
  `SearchDocsResponse.citation_mapping`.
- [[web-search]]: produces web sections and reuses numbers in `open_url`.
- [[tools-framework]]: the call index that offsets each tool's number range.
- [[context-assembly]]: places the citation reminder last.
- [[core-chat-loop]]: `ChatFeature` holds the prompt mapping, and the renderer
  and `project_response` produce the emitted set for save.
- [[streaming-protocol]]: the `CitationInfo` packet.
- [[chat-persistence]]: stores the emitted mapping and replays it on reload.

---

## Recipes

- `citeable-tool` **A new citeable tool.** Copy how `WebSearchTool` is wired; list the
  current set in `chat/citation_utils.py:CITEABLE_TOOLS_NAMES`. Add the tool
  name there (for a tool with shapes, the name from each shape); it turns on
  the citation reminder in `build_chat_reminder` even when a call finds
  nothing. Start its numbers at the offset in
  [[#number-block-per-tool-call]]. Return a `SearchDocsResponse` with
  `citation_mapping`, and put every cited document in `search_docs`.
  `chat/tool_results.py` owns the contract of every details type that carries
  documents: `tool_result_sources` reads documents and numbers,
  `saved_result_details` and `restored_result_details` drop and refill
  documents on save and reload.
  The agent, the saved tool history and history restoration call these
  functions. The reminder reads them through
  `chat/citation_utils.py:result_cites_documents`. `tool_result_sources` drops
  numbers whose document is not there.
  A details type that the module does not know carries no numbers, so its
  markers render as nothing. A tool that carries documents in a new
  details type changes only that module. Code mode keeps documents only in its
  calls' search details; the module derives the result's documents and numbers
  from the calls of every window (`CodeModeExecutionResult.all_calls`), so
  calls in the cell's closing record add theirs to that observation, and save
  and restore rewrite the calls with `CodeModeExecutionResult.map_calls`. If
  the tool sets `merge_list_argument`, expect merged calls to share one number
  block.
- `save-path` **A new save path.** Copy the call in
  `db/chat_response.py:save_chat_response_to_db`; list the
  callers with `git grep -n 'save_chat_turn(' backend/onyx`. Pass both
  mappings ([[#persist-emitted-subset]]). Confirm that a reload through
  `server/query_and_chat/session_loading.py:translate_assistant_message_to_packets`
  shows the same citations as the live stream, and that the next turn does not
  reuse a number ([[#history-owns-numbers]]).
- `investigate-missing-citations` **Investigate "citations disappear" or "a
  citation opens the wrong source".** Capture the stream in the browser network tab. If no
  `citation_info` packet arrives for a number that the text shows, the
  processor had no mapping: check that `tool_result_sources` handles the
  tool's details type and returns the cited numbers. If the packet arrives but the marker renders
  as nothing, the document is missing from the message's documents
  ([[#unresolved-citation-silent]]). If a number points at the wrong source,
  look for two tools that share a number block ([[#number-block-per-tool-call]],
  [[#first-mapping-wins]]), or a number reused from an earlier turn
  ([[#history-owns-numbers]], [[#restored-turn-keeps-numbers]]). If the live
  answer is right and the reload is wrong, check the saved rendering's
  `citation_documents` and `ChatMessage.search_docs`, which drive the replay.
  Check `ChatMessage.citations` after that, for `chatState.citations` and older
  messages. If a turn saved no citations at all, look in the logs for a
  `project_response` failure ([[#persist-emitted-subset]]).

---

## Verification

- Unit tests in `backend/tests/unit/onyx/chat/` cover the processor and the
  citation helpers. The web renderer tests sit beside
  `web/src/lib/timeline/chat/message/MemoizedTextComponents.tsx`. Prompt or format
  changes also need a citation eval.
- By hand, ask a question that forces a search. Each marker must open a source
  card, and the toolbar "Sources" button's panel must list the same documents
  under "Cited". Reload the
  session: the same numbers must resolve to the same documents.
