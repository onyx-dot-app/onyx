# Chat history compaction

The shared Agent compacts context during execution. Chat and research agents, including their children, use the same stage.
See [the runtime guide](../agents/README.md#compaction) for its behavior.

Each checkpoint records summary text and the ID of the last covered message.
Messages keep their identities across execution, storage, and history loading.
This includes user messages, file context, assistant messages, and tool results.
A cutoff can fall within a saved response, but cannot split a tool call from its result.

For chats that retain content, Chat saves a new summary as a `ChatMessage`:

- `message_type=SUMMARY` excludes the row from public chat history.
- `parent_message_id` identifies the response where compaction occurred.
- `message` contains the summary.
- `last_summarized_message_id` identifies the last covered SDK message.

The cutoff is a string because SDK messages can be parts of a chat response or generated file context.
Existing integer cutoffs migrate to `chat:<id>`, which identifies the end of the original chat message.

History loading selects the summary from the chosen branch. The runtime finds its cutoff in the loaded messages.
It discards the checkpoint and logs the reason if that cutoff is absent or splits a tool-call group.
Reusing a summary creates no new summary row.

When the cacheable prefix of the step's request holds the summarized history, the summary request extends it, so it sees attachment text that is still in the model context.
The batch fallback receives file names and IDs instead of uploaded attachment text.
Both receive findings discussed in assistant messages and tool results.
The full attachment text remains in recorded history. Project and persona file text is injected separately from compaction.

A summary records what the agent knew when it was created. Changes to file content do not invalidate it.
Chat lists files removed from context. The agent can reread them only if its available tools support file access.
Without those tools, facts that are only in the attachment body, and not in the summary, are unavailable after compaction.
Compaction selects the cutoff before summarizing. Request-only additional context stays in the trailing prompt suffix and is not summarized.

For chats that retain content, emergency truncation saves its cutoff in a SUMMARY row with empty summary text.
Later turns reuse that cutoff instead of restoring discarded history.
Content-free temporary chats keep the root checkpoint with conversation content in the temporary store,
including empty-summary cutoffs. They never write summary content to PostgreSQL.
Regeneration validates the cutoff against the selected history before using it.

## Compaction before the prompt cache expires

A user who returns after the provider's cache entry expires makes the next turn write the whole history to the cache again.
`chat/cache_expiry.py` compacts an idle chat shortly before that happens, when compaction costs at most half of the write it saves:

- The prompt cache adapter gives the cache lifetime of the turn's model (`cache_lifetime_seconds`). Models without one are not compacted.
- When a turn completes and saves, `schedule_compaction_before_expiry` applies the cost rule to the last request's usage with the model's prices (`llm/cost.py`).
  It adds a marker to one set in the shared cache: the tenant, chat, response, start time and cache digest (`llm/model_request.py:prompt_cache_digest`) of the last request, and the lifetime.
  The digest covers the model configuration (including its reasoning settings, endpoint and the region, project and API surface in `custom_config`, without credentials), the system prompt, the tools, the options that key the cache (all but the output limit), and the cacheable messages before the first model output, such as project and agent instructions and files.
  A deployment without Celery workers (`DISABLE_VECTOR_DB`) records no markers.
- Only a turn that the server starts with the question tool qualifies: one model, no deep research, no bot or incognito chat.
- A beat task (`background/celery/tasks/chat_compaction`) reads the set every 30 seconds.
  It sends a compaction for each marker in the last 30% of its lifetime and drops expired markers.
  A drain reads at most 10,000 markers. Only the drain whose removal claims a marker sends it.
- The compaction task skips a chat whose selected branch no longer ends with the response, or that has a newer message.
  It prepares the next turn without a new message (`prepare_chat_turn` with `request_rebuild`), builds its first request (`Agent.step_request`), and checks the chat again.
  The rebuild takes no sandbox copy generation, so the chat's file copies stay as they are.
  It skips a request whose cache digest differs from the marker's, and an entry that expires within 10 seconds.
  It then summarizes with the cache-reading request only, bounded by the time left, and saves a SUMMARY row on the response.
  Usage records charge the summary to the chat's user.
- Failures are logged. Nothing retries, and the user sees no change except the summary that the next turn loads.

A user who returns during compaction gets no saving on that turn, which starts without the summary.
A later turn on the branch loads the summary of its nearest ancestor, so a newer summary wins and a branch that forks before the response, such as a regenerated answer, never sees this one.
