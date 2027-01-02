# Context Assembly

> What the LLM sees on each step of a turn: the system prompt, the per-user
> block, the custom agent prompt, project files, history, file notices and the
> trailing reminder, kept within the token budget by the runtime's compaction. A
> wrong change here rarely raises an error; the answers just get worse.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE

---

## User experience

- **Custom agent instructions** apply for the whole chat, not only the first
  few turns. Inside a project, the project instructions also apply. When the two
  conflict, the agent instructions win.
- **Subagent role.** Child chat agents add fixed delegation instructions after the shared
  system and user instructions, before the custom instructions, files and history. The
  block contains no agent identity or task text. A typed subagent's own prompt comes
  after the custom instructions, so that they do not override its job.
- **Personal context.** The assistant knows the user's name, email, role,
  directory profile, preferred language, preferences and memories. An agent
  author can write `{{user.<key>}}` in an agent prompt, and each user sees their
  own value. A known key with no value becomes empty text. An unknown key stays
  as written, so the author can see the typo.
- **Files attached to one message** are part of the chat at that point. In a
  long chat they can drop out of the prompt. If the agent has the file reader
  tool, the model is told which files it lost and how to read them. Without it,
  the model is not told ([[#forgotten-files-need-metadata]]).
- **Project files** that fit go into every step as full text and can be cited.
  Project images stay beside project text in the fixed preamble. A project that is too
  large is searched instead ([[projects]]).
- **Long chats** keep working. When a request reaches about 85% of the model's
  usable input, older history is summarized before the model call. Subagents
  do the same. The user sees a "Context compacted" divider, not the summary.
- **Admins** can override the built-in system prompt on the default assistant.
  A null `system_prompt` inherits the built-in prompt. An empty string is an explicit
  override. An agent can replace the base prompt fully.
- **Images and model switches.** When a chat has images and the user switches
  to a model without vision, the model sees a text marker for each image, not
  the image. With `ENABLE_AZURE_IMAGE_CAP=true`, an Azure model gets at most 50
  images per request: the most recent ones, and a notice of how many were
  dropped. Bedrock gets at most 20 images of one message.
- **Large images.** The model gets a smaller copy of an attached image that a
  provider would refuse. With many images each copy is smaller still, and then
  the oldest images are left out, with a notice. Downloads, previews and tools
  use the original.
- **Incognito.** A usage-only session retains questions, their picked skills, text-file messages,
  image references, and full tool results in temporary history
  ([[#usage-only-history-shape]]). Request-only context reaches the current turn
  through its trailing reminder. If the stored conversation expires, a new
  message continues without the earlier messages and with no error
  ([[chat-persistence]]).
- **When it breaks**, users report that the assistant "forgot" a file, ignored
  the agent's instructions, narrated citation numbers, or lost the thread. None
  of these shows a stack trace. When the instructions and the current question
  do not fit the model's window, that model's answer ends with a generic,
  retryable "An unexpected error occurred" message, not a context-limit message
  ([[#fixed-parts-must-fit]]).

---

## Scope

This component owns the content and order of the prompt, the prompt text, the
token reservation, the budget that decides whether project files fit inline,
the file notices, image replay, and what a compaction summary looks like to the
model. The chat agent of [[core-chat-loop]] calls the prompt builders on each
step; that document owns when a step runs.

Neighbours:
- [[agent-runtime]]: when compaction runs, the input budget, truncation and the
  checkpoint rules.
- [[citations]]: the document JSON shape, numbering and the citation guidance
  text.
- [[projects]]: whether project files go inline or through retrieval.
- [[chat-persistence]]: how saved history is rebuilt, the summary rows, and the
  incognito store.
- [[file-store-and-user-files]]: upload, token counts and file lifecycle.
- [[chat-preferences]]: memories, preferences and language.

---

## Architecture

`chat/agent.py:ChatFeature._prepare_step` calls
`chat/prompt_utils.py:build_chat_prompt` to pick the instructions and the
reminder. The runtime then calls `chat/prompt_utils.py:prepare_prompt` on the
working history, after it applies any compaction checkpoint, and again for each
compaction candidate. The list on each model call:

```
[system]                    base prompt, shared user-information framing, tool guidance   stable
[user information]          SYSTEM message: per-user block, MEMORY.md of the snapshot    stable while warm
[skills catalog]            SYSTEM message: the snapshot's chat skills                  stable while warm
[deferred namespaces]       SYSTEM message: code mode's deferred namespaces, full list    stable while warm
[agent role]                SYSTEM message: subagent role, or how a root uses its agents  stable
[custom agent prompt]       SYSTEM message under "# Custom Instructions"                  stable
[subagent type]             SYSTEM message: a typed subagent's own prompt                 stable
[chat files]                USER message: chat session ID and the chat's file IDs          stable
[project files and images]  USER message, JSON documents and image content blocks          stable
[conversation summary]      USER message, when a compaction checkpoint applies            stable
[chronological history]     questions, attachments, assistant messages, full tool results stable
  [tool images]             in each tool result, or a USER message after a step's last tool result (route)
  [mentioned picks]         USER message: recorded <skill> SKILL.md, or an <integration> message, right after the message that picked it
  [other agent label]       USER message: <agent> with the name of another agent, right before an answer that it wrote
  [context change]          USER <system-reminder> before the first assistant message told of another chat context snapshot
[context change]            the same, for the current step, when its chat context changed
[request-only context]      USER reminder, supplied only for the current request
[oversized-files notice]    USER, names the retrieval tools offered this step
[forgotten-files notice]    USER, files that are not in the working history
[reminder]                  USER, wrapped in <system-reminder>
[image-drop notice]         USER reminder, only when an image cap dropped images
```

`llm/multi_llm.py:prepare_request_messages` joins the leading SYSTEM
messages into one unless the cache adapter's
`caches_leading_system_messages_separately` is true (only the Anthropic
adapter). Some chat templates, such as Qwen's on vLLM, reject a second system
message with a 400 ([[#instructions-lead-as-system]]).

The notices and reminders change between steps, so they stay after the stable
prefix. Claude models that bind thinking to the conversation (Fable and Mythos
5.1+, Opus, Sonnet and Haiku 5.5+) reject a thinking block when anything sent
before it changed, so the chat agent resends each earlier step's context before
that step's assistant message (after the chat context change reminder of that
step), and only the current run keeps its thinking. Prompt assembly marks the stable part as cacheable
(`chat/prompt_formatting.py:prepare_model_messages`), and provider-side prefix
caching uses it for supported providers. Unsupported providers and Gemini, which caches implicitly, use the
no-op adapter, which adds no cache markers. Anthropic breakpoints mark the head, the context before the newest
user message, and the tail. This lets different questions reuse shared files while
tool rounds reuse the growing history. List-valued messages carry their breakpoint
on the final content block so image prefixes reach the provider cache.
Caller markers in the prefix and suffix count toward the four-breakpoint limit.
The adapter preserves them and uses remaining slots for the tail, head, then context.
User-message continuation keeps message markers on separate content blocks so
merging preserves the prefix and suffix cache boundaries.
The OpenAI adapter flags the system message and every user
message of the cacheable prefix. The system marker lets a new chat read the tools and
instructions that another chat cached. On supported OpenAI and Azure API requests
(`llm/prompt_cache/providers/openai.py:uses_explicit_cache_breakpoints`), the LLM
wrapper turns each flag and every tool result into an explicit breakpoint. Later steps
and turns repeat these markers, so they read the entries earlier requests wrote.
Requests with nothing to mark keep implicit caching. `prepare_prompt` copies
the messages it receives and never changes recorded history. Within one step it
replaces a search passage that repeats an earlier result's passage (same
document and text) with a pointer to that result
(`chat/prompt_utils.py:_deduplicate_search_passages`), so a change to the
search result JSON must keep that parse working. Each agent passes its
`search_passage_cache`, so each step's results are parsed once per agent. Later turns retain saved tool-result
content until compaction or truncation moves the cutoff past it. A placeholder is used when a legacy record has missing or empty output.
Compaction controls history growth; starting a new user turn does not rewrite
previous evidence. A code mode result keeps what a later turn needs in its own
content ([[chat-persistence#code-mode-replay-content]]).
The skills catalog is per user, so it is a separate message and not part of
the shared system prompt. Each agent reads the user's current chat skills
once, when it is built, and renders the catalog for its own model's window
(`tools/tool_implementations/skills/skill_tools.py:skills_catalog`).

### Chat context snapshot

Three sections before the history can change between turns: MEMORY.md in the
user information, the skills catalog, and the code mode deferred namespaces
([[code-execution#code-mode-nested-calls-are-real-calls]]).
`chat/context_snapshot.py` keeps them as one snapshot (`ContextSnapshot`), so
a cached prompt prefix can be reused:

- Each turn reads the user's current memory, skills and integrations; the
  snapshot, not the turn setup, keeps a warm prefix the same.
- Each step keeps how its snapshot differs from the step before
  (`ChatMessageMetadata.context`, a `ContextChange`: the changed sections, or
  at a baseline the sections that differ from the step before, every section
  when no step before has one). The same form is in memory, in run
  checkpoints and in saved history (`MessageRendering.context`), and
  `step_context` folds the changes over the whole history. The runtime
  records when it sent each step's request and to which provider, model and
  tool family (`AssistantMessage.request`, a `SentRequest`), which saved
  history keeps with the message.
- `step_context` decides each step. A step is a new baseline when no earlier
  step has a known snapshot, when a run starts and the newest request went
  to another model (another provider, model or tool family) or more than its
  cache lifetime ago (`PromptCacheProvider.cache_lifetime_seconds`, 5
  minutes when it gives none), when the compaction checkpoint differs
  from the one of the last baseline (`StepInput.checkpoint`), and when
  MEMORY.md leaves the prompt (the user turned memory off), so no reminder
  repeats an earlier MEMORY.md. Steps within a run are otherwise warm.
- The prompt prefix holds the snapshot of the last baseline: the user
  information has its MEMORY.md, and `prepare_prompt` adds the skills catalog
  and the namespace list. `change_reminders` adds a user-turn
  `<system-reminder>` before each later step whose snapshot differs, and at
  the end for the current step: namespaces added or removed, MEMORY.md
  changed (with its whole text), skills
  removed, with a changed description or added, and
  the whole list of integrations that skills need and the user cannot use,
  when that list changes. Reminders
  before the baseline are left out, since the prefix holds those changes.
  Earlier requests of a warm chat stay a prefix of later ones.
- History loading attaches each saved change to its message
  (`chat/response.py:restore_response_sources`), for the root
  (`chat/chat_utils.py:capture_chat_history`) and for an agent that a later
  message restores (`db/chat_subagents.py:_load_history`). A saved change
  can keep a MEMORY.md text after the user deletes that memory. Temporary
  chats keep no change, so each of their turns starts a new baseline.

The chat files message gives the chat session ID and lists the files the
agent can use, with the ID that `GET /chat/file/{file_id}` accepts: the
chat's attachments, the project's files and the agent's
(`chat/files.py:list_session_files`). It is a user message, because it is
data and not an instruction. Above
`SESSION_FILE_LIST_MAX_FILES` files or `SESSION_FILE_LIST_MAX_CHARS` of list
it gives only their count, and the turn gets the `list_files` tool
(`tools/tool_implementations/list_files/list_files_tool.py`), which pages the
files and filters them by a name glob and by source. In code mode `list_files`
and `read_file` are DEFERRED functions of the `chat_files` group, because a
chat can get them after it starts. The FileReader accepts an
attachment's user file ID as well as its stored file ID. Tools that take a chat session ID or a file ID get
their values from it. It is built once per turn, so a new file changes the
prefix from this message on.
Mentioned skills are recorded history. When a message is accepted, each
pick is stored as a record and a `<skill>` message with the cut SKILL.md and
its token count ([[skills]]): a question's in `chat_message.mentions` and the
deferred `chat_message.skill_messages`, which only
`db/chat.py:load_message_branch` loads, and a message sent into a running
response in its accepted input, with its records in its metadata
(`chat/models.py:ChatInputMetadata`). History puts one user-role `<skill>`
message for each pick right after the message that picked it (id
`<message id>:skill:<version id>:<skill path>`), built from the stored message:
`chat/chat_utils.py:convert_chat_history` for a question and
`chat/models.py:accepted_input_messages` for an accepted send.
A picked integration stores no message: `chat/models.py:mention_messages`
builds its `<integration>` message (id `<message id>:integration:<id>`) from
the record's name, id and kind on every load, so it is the same text each
turn and keeps the prompt cache, with an estimated token count.
Old turns never read the skill again, so their prompt stays the same after
the skill changes, is deleted or is hidden from the user. A skill message has
`PromptMetadata` with `is_input_context` (from `CompactionMetadata`,
predicate `agents/compaction.py:is_input_context`) and the stored
`token_count`: it belongs to the message before it and is never a user turn.
Compaction never takes it as the user's task
(`agents/compaction.py:messages_after_compaction`), the summarizer sees it,
and compacted history drops it with the summarized prefix. No cut falls just
before one (`agents/compaction.py:history_boundaries`), so a kept message
keeps its skills. Message text never mentions a skill; an agent message
mentions none.
The `<agent>` label (`OTHER_AGENT_ANSWER_LABEL`) is `is_input_context` of the
question before it and `labels_next` of the answer after it
(`agents/compaction.py:history_boundaries`), so no cut falls between the
question and the label or between the label and its answer. It depends on the turn's agent, so a switch of
agent misses the prompt cache. A usage-only incognito chat gets no labels:
its temporary history (`chat/history_store.py:RedisChatHistoryStore`) keeps
the stored messages. A full-history incognito chat is labeled like any chat.
`backend/onyx/chat/README.md` has worked examples of the fixed
preamble and growing history.

**Rich answers.** `ChatTurnSetup.renders_rich_answers` decides whether a
turn gets rich answers: the root agent's Mermaid line and the widget tools
([[tools-framework]]) follow that one value; subagents get neither. It
belongs to the chat session, not to the client that sent the turn, so a user
who moves between phone and web in one chat gets the same answers.
`chat/process_message.py:prepare_chat_turn` sets it once, false only for a bot
session (`ChatSession.onyxbot_flow`) or a turn whose `SendMessageRequest.origin`
is in `backend/onyx/server/query_and_chat/models.py:OTHER_SURFACE_ORIGINS` (the website widget, the Slack and Discord bots, the desktop
launcher and `api`; a request that an API key or a PAT authenticates always
sends as `api`, or `discordbot` for the Discord bot's key). Every other turn
gets them: the web app, the extension, mobile, and the turns that the server
starts (queued, resumed, scheduled), which send no origin (`unset`).

**System prompt.** `chat/prompt_utils.py:build_system_prompt` resolves the
`{{CURRENT_DATETIME}}`, `{{CITATION_GUIDANCE}}`, `{{REMINDER_TAG_DESCRIPTION}}`
and `{{DIAGRAM_GUIDANCE}}` tags (the last has text only when the turn's
turn gets rich answers, see the note above, and in token estimates), adds the shared user-information framing and company context, then adds
a `# Tools` section with the guidance that spans tools: the search guidance,
open a URL after a web search, the sandbox tools and code mode. With sandbox
tools, a `# Environment` section with the VM's facts ends the prompt; it is the
only text that names one chat. In a turn without a sandbox, a `# Files` section
takes its place: it tells the model that it cannot create files, and whether an
admin must make sandboxes available or the user must use a regular chat
(`chat/process_message.py` chooses it as `ChatTurnSetup.files_section`, from
`sandbox_tools_available` and the turn). Each built-in tool's
own guidance is in its description (`prompts/tool_prompts.py`, for example
`POSTGRES_QUERY_DESCRIPTION`), so it reaches code mode stubs too. Stubs clip a
description at 2,000 characters
(`tools/tool_implementations/code_mode/stubs.py:MAX_TOOL_DESCRIPTION_CHARS`). `build_chat_prompt` calls it with
`include_user_info=False` and without `should_cite_documents`. The per-user
block goes into a separate message from `build_user_information_prompt`, so the
system message stays the same for every user. Two callers use
`build_system_prompt`: `build_chat_prompt` for the live prompt, and
`calculate_reserved_tokens` for the token estimate with
`all_guidance_family`, the tool family whose names it uses. A new parameter must reach both, or the
reservation undercounts. A change to the base prompt reaches normal chat turns
and the Slack bot. It does not reach
an agent that replaces the base prompt.

**Tool definitions.** Action preferences keep the full tool definitions and order.
The selected Action appears in a request-only trailing reminder, outside the cached
prefix. When project files replace retrieval, preparation omits an enabled,
configured, allowed Search preference and its reminder. Chat's final step uses `NONE` and
keeps the same tool definitions and system prompt; the cache effect depends on the
provider ([[llm-providers#none-tool-choice-keeps-tools]]).

**Custom agent prompt.** `chat/prompt_utils.py:combine_chat_instructions` labels
project and agent instructions when both exist, and tells the model to follow
the agent on a conflict. `build_chat_prompt` puts them in a system message under
`prompts/chat_prompts.py:CUSTOM_INSTRUCTIONS`, whose heading separates them from
the user's memory in the message before. The default assistant gives no agent instructions. If
`persona.replace_base_system_prompt` is set, the persona's own prompt is the
system message, and the custom agent prompt holds only project instructions. If
the default base prompt is empty, the custom agent prompt becomes the system
message (`build_chat_prompt`).

**Reminder.** `chat/prompt_utils.py:build_chat_reminder` starts from the persona
task prompt, or the open-URL nudge after a web search that found results when
the agent has the open-URL tool and steps remain. The open-URL nudge replaces
the task prompt only when this turn has no image-generation calls. Image
generation does not replace the task prompt, including failed calls and steps
that also search.
`chat/prompt_utils.py:build_reminder_message` then adds the last-step reminder,
the citation guidance when saved history has citation sources, a citeable tool
has run in this turn, or the turn has project files (inline or searched).
Saved sources do not trigger old image, file, or open-URL reminders.
It adds the file reminder after Python makes a file,
and the image reminder when this turn has a result with generated images.
Failed image calls without images do not add the image reminder.
`chat/prompt_formatting.py:prepare_model_messages` wraps it in
`<system-reminder>` tags.

**Budget.** In setup, `calculate_reserved_tokens` reserves a worst-case system
prompt (`all_guidance_family`, so it overshoots on purpose), the longest
description of each built-in tool with guidance, the
replacement and agent prompts, and the files attached to the new message. Then
`chat/files.py:extract_context_files` uses the window that remains, for the
smallest model of the turn, to decide whether project files go inline
([[projects]]). On each model call, the runtime counts the whole assembled
request, tool definitions included, against `agents/compaction.py:context_budget`.
When the run has no cached counts, a byte upper bound can prove the request
fits below the compaction trigger with full output capacity. Otherwise the
runtime counts text with `cl100k_base`. Both paths include a fixed estimate
per image and cap output with `llm/token_budget.py:resolve_token_budget`
([[agent-runtime]]).

**Compaction.** The runtime summarizes or truncates older history before a model
call ([[agent-runtime]]). The summary reaches the model as a user message in
`<conversation_summary>` tags after the head
(`prompts/chat_prompts.py:CONVERSATION_SUMMARY`), and the history after
its cutoff follows. The summary request is the cacheable prefix of the assembled request
with `prompts/compression_prompts.py:AGENT_COMPACTION_PROMPT` appended as the
last user message, in the `prompts/chat_prompts.py:CONVERSATION_SUMMARY_REQUEST`
tags. `CUSTOM_INSTRUCTIONS` exempts a message in those tags. Without that, an agent
that refuses other topics can refuse the summary, and the refusal replaces the
history. A provider with prompt caching reads the cached prefix, and
the model sees the conversation as it saw it. Request-only context, file notices
and the reminder are in the uncached tail, so they stay out of the summary. When
that request does not apply or gives no usable summary,
`agents/compaction.py:compact_history` summarizes transcript batches instead,
unless the caller passes `batch_fallback=False` and gets `ContextLimitError`. The
batch fallback sends `AGENT_COMPACTION_BATCH_PROMPT` as its system prompt and
replaces attachment text with the file name and ID
(`PromptMetadata.compaction_text`). Facts that only an attachment body holds
can be lost with the summarized prefix; the forgotten-files notice and a file
tool recover them. In a session that keeps
content, `db/chat_response.py` saves a changed summary as a `SUMMARY` row whose
parent is the response where compaction ran. The next turn loads the summary of
the nearest ancestor on its branch (`db/chat.py:find_summary_for_branch`), so a
sibling answer or a branch that forks earlier does not see it. A truncation
fallback saves its cutoff in an empty `SUMMARY` row, so later turns do not
restore the discarded prefix. A content-free incognito session saves no summary
row; its temporary state retains the root checkpoint for later turns.
Regeneration validates the cutoff against the selected history. `chat/COMPRESSION.md` describes the stored form.
An idle chat on a model with a known cache lifetime can also get a summary
shortly before its prompt cache entry expires (`chat/cache_expiry.py`): a
turn that ends sends a delayed Celery task when compaction costs no more than
half of what it saves on the next turn's first request. That saving counts the
cache write and, when the compacted request falls below a long-context price
tier, the tier premium on the full request. Shortly before the entry expires, the task
rebuilds the next turn's first request without a new message
(`Agent.step_request`) and saves the summary on the latest response. It passes
`batch_fallback=False`, so it never summarizes uncached transcript batches.

**Images in history.** `chat/prompt_formatting.py:prepare_model_messages` runs
on each request. It takes `LLMConfig.supports_images`, or the model catalog when
that is unset. For a model without vision, history images become text markers.
`chat/prompt_formatting.py:_select_request_images` fits the attached images into
the request: `resolve_image_cap` sets the Azure cap, Bedrock gets 20 images per
message, and `file_store/model_images.py:model_image` gives the bytes of each
image. An image within `STANDARD_MODEL_IMAGE` goes out unchanged, another one as
a stored JPEG copy, so each turn sends the same bytes. `REDUCED_IMAGE_LABEL`
tells the model both sizes and not to guess text that it cannot read. Above 20 images (tool
images count too) or above `_max_image_bytes`, every image uses
`COMPACT_MODEL_IMAGE`. Then the oldest images leave in groups of
`_IMAGE_EVICTION_STEP`. A reminder notice counts the dropped images.
`_max_request_bytes` picks the request limit from the endpoint. Claude behind a
gateway gets the smallest one, because the platform behind it is not known. Once
a chat has tool images, attached images leave them `_TOOL_IMAGE_SHARE` of the
bytes, and `chat/tool_images.py:shown_positions` fits the tool images into what
is left. The cache-prefix estimate (`llm/model_request.py:cache_split_stats`)
counts what is sent, not the stored token counts.

**Tool images.** `prepare_model_messages` also builds, on each request, the
images of the image files in `CustomToolCallSummary.files` of each direct tool
result, and the images that a code mode program shows with `image()`
(`CellWindow.images`; `chat/tool_images.py`). Where they go
follows the route (`llm/model_capabilities.py:tool_results_take_images`, which
mirrors `LitellmLLM._completion`):
- The OpenAI Responses bridge, Anthropic Messages, Claude and Nova on
  Bedrock, and Claude or Gemini 3+ on Vertex AI take image parts in a tool
  message. Bedrock Pixtral rejects them, and Gemini 2.x does not see them, so
  those models and other Bedrock models take the separate message. The images go in the
  result's request-only `ToolResultMessage.model_parts`, which
  `llm/model_request.py:format_provider_message` sends as content parts after
  the text. History never keeps them. Bedrock then needs no "Please continue."
  assistant turn, and `llm/multi_llm.py:_strip_tool_content_from_messages` keeps
  the images when Bedrock gets no tools.
- Chat Completions routes take only text in a tool message. The images go in
  one USER message after the last tool result of the step. It must follow all
  the step's results: `agents/execution_records.py:completed_tool_call_ids`
  stops at the first other message and drops later results.

A model without vision, an image over `MAX_MCP_IMAGE_BYTES`, bytes that do not
decode, and the oldest images above `MAX_MCP_IMAGES_PER_REQUEST` (any provider)
get a marker that names the tool and the file ID. The cap leaves out the oldest
images in groups of `MCP_IMAGE_EVICTION_STEP`, so the cached prefix changes
once per group of new images. Images are shrunk to `MAX_MCP_IMAGE_SIDE_PX` and
counted at `IMAGE_TOKEN_ESTIMATE` each. No bytes are saved, so the live turn, a
replay and an approval resume build the same content. Each image part keeps its
marker as `ImageContentPart.fallback_text`. When the provider rejects image
input before any output (`llm/exceptions.py:rejects_image_input`, raised as
`LLMImageInputError`), `agents/runtime.py:_retry_with_images_as_text` sends the
request again with those markers, and the rest of the run does the same.

---

## Contracts and traps

1. `reminder-last-head-stable` **The reminder follows everything else, and the
   system prompt stays byte-stable across steps.** Models attend most to the
   last tokens, so per-step guidance (citations, open-URL, last step) goes into
   the reminder. Only the image-drop notice can follow it. The head prompt must
   not change between steps, so the provider prefix cache holds. It must not depend on
   the tool results so far, the tools offered this step or the last-step flag.
   Tool guidance uses the agent's configured tools (`ChatFeature.application_tools`),
   not the step's tools. The date has day precision.
2. `no-citation-guidance-in-system-prompt` **Citation guidance is never in the
   live system prompt.** A `{{CITATION_GUIDANCE}}` tag in the base or agent
   prompt resolves to empty. The same tag in a persona task prompt resolves to
   the guidance once citing applies (saved history has citations, a citeable tool
   ran, or the turn has project files), because the task prompt is in the reminder.
   `all_guidance_family` adds the guidance only for the token estimate.
3. `instructions-lead-as-system` **System messages hold instructions and lead the
   prompt; files and conversation are user messages after them.** The custom agent
   prompt is a system message in the fixed preamble. A compaction summary is a user
   message, because it holds text from users and tools that must not get system
   authority. The system messages go from general to specific, because models give a
   later instruction priority: agent role, custom agent prompt, then the prompt of a
   typed subagent. A named agent (`mention:<id>`) gets its spawn line there without the
   typed subagent's sentence that the parent reads the answer: the user reads it, so the
   format rules for the user apply. A system message after a user message makes every request fail on a
   chat template that allows only a leading one, such as Qwen's on vLLM. Do not
   move the custom agent prompt ahead of each new question.
4. `reserve-before-extract` **Reserve before you extract.**
   `chat/prompt_utils.py:calculate_reserved_tokens` runs before
   `chat/files.py:extract_context_files` in
   `chat/process_message.py:prepare_chat_turn`. Reverse them and a large project
   takes space the prompt needs. Extraction runs after history assembly, and
   in a usage-only session after the temporary history save. Its reservation
   adds the stored token counts of the current input's skill messages, from
   history or temporary history, so a usage-only regeneration counts them too.
5. `fixed-parts-must-fit` **The fixed parts must fit, or the response fails.**
   The head prompt, project files, notices, the reminder and the newest
   question and request-only context always stay. Before the first model step,
   the question's attachments also stay. After a tool round, compaction can summarize this
   turn's earlier tool rounds and attachments, and truncation can drop the
   attachments ([[agent-runtime#run-input-protected]]).
   `agents/runtime.py:_truncate_context` raises
   `agents/compaction.py:ContextLimitError` when the rest does not fit. That
   error is a `ValueError`, so `llm/exceptions.py:litellm_exception_to_safe_error`
   reports it as `UNKNOWN_ERROR`, not `CONTEXT_TOO_LONG`. A new large fixed
   element makes this error more frequent. In a chat with a sandbox, large
   tool results go to a file in the VM before they reach the history
   ([[code-execution]], `tools/tool_implementations/sandbox/spill.py`). This
   makes the error less likely but does not prevent it: the limits count
   characters, not tokens, and some tools are exempt from them.
6. `forgotten-files-need-metadata` **A forgotten-files notice needs file
   metadata.** `chat/process_message.py:prepare_chat_turn` clears the metadata
   map when the persona has no file reader tool. Then a file that compaction or
   truncation removes is not disclosed. With the map, `prepare_prompt` lists
   every attached file whose message is not in the working history.
7. `file-notice-names-offered-tools` **A file notice names only tools the model
   has this step.** `chat/prompt_utils.py:_create_file_tool_metadata_message`
   prefers `read_file`, then internal search (only for files with
   `FileToolMetadata.indexed`; `SKIPPED` uploads such as code files are not),
   then the sandbox shell (`exec_command` or `bash`, in `SHELL_TOOL_NAMES`):
   a sandbox chat has the rest of the files in its VM under `attachments/`.
   Other files go under a header that says no tool can read them. A notice that names a
   missing tool, or search for an unindexed file, makes the model guess or
   search the web.
8. `history-builder-callers` **`chat/prompt_utils.py:prepare_prompt` has
   two callers.** `ChatFeature` and the prompt visualizer
   (`backend/scripts/prompt_visualizer/preview.py`) call it. Check both after
   you change the signature or order.
9. `replace-base-drops-user-block` **Replacing the base prompt drops the
   per-user block.** With `replace_base_system_prompt`, the author's prompt is
   the whole prompt: no user-information message (its `{{user.<key>}}`
   placeholders name the details it wants). With an empty default prompt,
   `build_chat_prompt` sends `build_user_details_prompt` (name, email, role and
   directory profile) as the user-information message. Memories and
   preferences reach the model in neither case.
   `prompt_utils.prompt_has_user_info` is that gate;
   `ChatFeature` also uses it to leave MEMORY.md out of the chat context
   snapshot.
10. `prompt-change-needs-eval` **Prompt wording and position change behaviour a
    lot.** Moving one sentence in the system prompt changed
    instruction-following from about 30% to about 90% (`chat/README.md`,
    "Reasons / Experiments"). A prompt change needs an eval run, not only a unit
    test.
11. `new-context-element-decisions` **Each new context element needs five
    decisions.** Its position relative to the agent prompt and project files,
    whether `calculate_reserved_tokens` counts it, whether it belongs to recorded
    history or request-only prompt assembly, what each incognito mode stores
    ([[chat-persistence#incognito-decision-per-field]]), and whether a resumed
    turn needs it. Mentioned skills, for example, are recorded history: the
    accepted message stores each SKILL.md, history puts it after its message
    as input context, and the summarizer sees it but compaction never takes it
    as the task; `prepare_chat_turn` adds the current input's skill messages to
    the reservation; a usage-only session keeps the skill messages in temporary history
    while its content-free rows keep the picks without text; a restored agent
    reads the user's current chat skills for its catalog. Add request-only context through
    `prepare_prompt`, outside recorded history. Compaction cutoffs identify
    recorded messages; they must not reference request-only context. A resumed turn rebuilds `ChatFeature` only from
    `chat/models.py:ChatFeatureState` (`chat/restoration.py:restore_chat_agent`),
    not from the current persona or settings. A new prompt input that is not in
    that state and `chat/restoration.py:restore_chat_agent` is lost on resume.
12. `usage-only-history-shape` **A usage-only session retains complete input groups.**
    `chat/history_store.py:RedisChatHistoryStore.prepare_messages` combines
    the selected branch of temporary history with the accepted question and its
    preceding text-file messages ([[chat-persistence]]). The question's skill
    messages follow it in temporary history, and trimming and branch selection
    keep them with it. Regeneration reuses the saved question, its skill
    messages and attachments. Only new attachments need text extraction;
    earlier text comes from temporary history. Image references
    restore lazy file descriptors; temporary history stores no image bytes.
    Temporary file metadata preserves names and sizes for retrieval notices. The current
    branch and available tools still determine which files a notice can list.
    Full tool results and the compaction checkpoint remain in temporary state.
    Request-only context is supplied separately after stable history and rebuilt
    from feature state for an active run. It is not replayed on later turns.
    If regeneration or storage limits remove a checkpoint's cutoff, the runtime
    discards that checkpoint and budgets the remaining selected history again.

---

## Decisions

- **Caching targets aggregate cost across repeated calls.** Cache writes can
  cost more on a single call; later reads of large prefixes can repay many
  small unused writes. Evaluate token-weighted reads and writes, including
  misses, rather than request counts. The
  [cost model and examples](../../../backend/onyx/llm/prompt_cache/README.md#why-caching-is-always-enabled)
  explain the break-even point and why output length changes the percentage saved.

- **Agent instructions and project files form a fixed preamble.** The earlier
  design moved these blocks toward each new question to improve attention.
  That rewrote the prompt prefix on every user turn. The current design keeps
  them fixed and uses trailing reminders for focused guidance. The agent instructions
  were a user message until December 2026; they are now a system message
  ([[#instructions-lead-as-system]]).
  Evaluate long-history instruction following when changing this tradeoff.
- **History retains evidence until compaction.** Automatic tool-result removal
  changed cached prefixes and removed evidence needed for follow-up questions.
  Full results remain available while the runtime manages the context budget.
- **Attached files stay where they were attached.** User attachments remain
  beside their question; project files and images remain in the preamble.
  In a turn with the sandbox, each attachment's file message names its copy
  in the VM with an "In the VM: attachments/<id prefix>-<name>" line, counted in the
  message's tokens (`chat/files.py:build_file_context`), and the images of a
  message get one more message with a line for each image
  (`chat/chat_utils.py:convert_chat_history`). A path depends on its file
  alone (`chat/files.py:place_chat_files`), so a message keeps its lines
  and the prefix stays cacheable. The system prompt's `# Environment` section
  gives the layout of `attachments/` in every sandbox turn, so no tool
  definition changes when the chat gets its first file. Files that tools
  returned are files of their answer (`tool_output` descriptors): the file
  list gives them the source `tool`, they never become attachments, and
  their copies in attachments/tools/ get no per-file line.
  Only user attachments enter the prompt as text, so turn preparation
  extracts text only for the files of user messages
  (`chat/process_message.py:prepare_chat_turn`, `text_file_ids`). Files of
  assistant messages, such as published files, reach tools as bytes only.
  Changes to project content, configuration, image limits, or a compaction
  checkpoint can intentionally invalidate cache prefixes.

---

## Known issues

- **`LOG_ONYX_MODEL_INTERACTIONS` does nothing.** `configs/app_configs.py`
  still reads it, but nothing uses it, and it logs nothing.
- **A context-limit failure looks like an unknown error.** The user sees a
  retryable "unexpected error" when the fixed parts do not fit
  ([[#fixed-parts-must-fit]]).

---

## Dependencies

- [[agent-runtime]]: compaction, the input budget and the step hooks.
- [[agents-personas]]: `system_prompt`, `task_prompt`,
  `replace_base_system_prompt`, `datetime_aware` and persona files.
- [[projects]]: project instructions and the inline-or-retrieval rule.
- [[file-store-and-user-files]]: `UserFile.token_count` and file loading.
- [[chat-preferences]]: memories, preferences and language.
- [[tools-framework]]: configured tools gate guidance sections and file notices.
- [[llm-providers]]: the model sets the window, image support and the tokenizer for setup counts.
- [[chat-persistence]]: saved history and summary rows.

---

## Recipes

- `tool-guidance-section` **New tool guidance.** Guidance about one tool goes in
  that tool's description. Copy the Postgres tool: `PostgresTool.DESCRIPTION`
  is `prompts/tool_prompts.py:POSTGRES_QUERY_DESCRIPTION`, which names no other
  tool. Add the longest description of a built-in tool to the
  descriptions that `calculate_reserved_tokens` counts. Guidance that spans
  tools goes in the `# Tools` section: add it to both branches of
  `build_system_prompt`, the live prompt by the offered tools' called names and
  the token estimate (`all_guidance_family`) by that family's names. The
  sections follow the tool rank (`tools/ordering.py`).
- `workspace-setting-in-prompt` **A workspace setting in the system prompt.** Copy the company name and
  description: `prompts/prompt_utils.py:get_company_context` reads them from
  `Settings`, and `build_system_prompt` appends the result. Read the setting
  inside `build_system_prompt`, as that function does, so both callers get it
  and the reservation stays right. A workspace value is the same for every
  user, so it belongs in the system prompt; a per-user value goes in the
  user-information message. The text does not reach an agent
  that replaces the base prompt. Run an eval ([[#prompt-change-needs-eval]]).
  The `Settings` field itself is [[chat-preferences#new-workspace-option]].
- `per-cycle-instruction` **A new per-step instruction.** Copy `OPEN_URL_REMINDER`: its text is in
  `prompts/chat_prompts.py` and `build_chat_reminder` picks it. List the
  reminders with `git grep -n "_REMINDER = " backend/onyx/prompts`. Put the
  instruction in the reminder, not in the system prompt
  ([[#reminder-last-head-stable]]).
- `investigate-forgotten-file` **Investigate "the assistant forgot a file" or
  "ignored the instructions".**
  Reproduce in a normal (not incognito) chat with LLM tracing on
  ([[observability]]). The generation span from `tracing/llm_utils.py:llm_generation_span`
  holds the sent messages as `input_messages`. Or set a breakpoint at the
  return of `chat/prompt_utils.py:prepare_prompt`. Check the order in the Architecture diagram, whether a
  forgotten-files notice is present ([[#forgotten-files-need-metadata]]), and
  whether a `SUMMARY` row on the branch covers the turn that held the file.
- `compressed-chat-setup` **Set up a compacted chat for a test.** Copy
  `backend/tests/external_dependency_unit/answer/test_chat_compaction.py`: it
  patches `get_llm_for_persona` with a scripted model, sends a long turn, then
  lowers the model's `max_input_tokens` so the next turn compacts. A `SUMMARY`
  row appears in `chat_message` with its parent on the response.

---

## Verification

- Unit: `backend/tests/unit/onyx/chat/` covers message order, reminders, prompt
  caching, context files, the organization profile, the user language and
  incognito modes. `backend/tests/unit/onyx/agents/` covers compaction.
- External dependency: `backend/tests/external_dependency_unit/answer/test_chat_compaction.py`
  runs compaction through chat preparation and storage.
- Prompt text or order: run the eval harness in `backend/onyx/evals/` (see its
  README) before and after the change.
- By hand: in a project with files, attach a file to an early message and chat
  until compaction runs. Agent instructions must still apply, project files
  must still be cited, and a question about the early file must get a correct
  answer or a clear "not available", never a wrong answer.
