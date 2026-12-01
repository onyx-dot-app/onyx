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
