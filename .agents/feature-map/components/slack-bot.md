# Slack Bot

> A separate listener process answers questions in Slack: it turns each Slack
> event into an in-process chat turn and posts the answer to the thread. It skips
> the HTTP chat route, so each check on that route must be repeated here or
> accepted as absent.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE for the listener and the answer path. Standard answers are EE
([[standard-answers]]). Tenant acquisition across pods matters only on cloud.

---

## User experience

- **`SLACKBOT_V2_ENABLED` (default off) picks the answer path.** Off,
  `backend/onyx/onyxbot/slack/handlers/handle_message.py` calls
  `backend/onyx/onyxbot/slack/handlers/handle_regular_answer.py:handle_regular_answer`:
  one `run_chat_turn` per tagged question, an `ONYX_BOT_REACT_EMOJI` reaction,
  Helpful/Not helpful buttons and the optional feedback reminder DM. The
  listener then skips untagged thread replies and messages with only files. On, the bot
  works as the rest of this page describes. Delete the old module, the
  feedback buttons and the flag when the new bot ships.
- **A Slack user** tags the bot, sends it a DM, opens it in Slack's AI app
  pane, uses the "Ask Onyx about this" message shortcut, or posts in a channel
  that is set to answer every message. The bot adds no reaction.
  The thread status shows the current step, and the whole answer with its
  sources is posted at the end ([[#answer-posted-at-the-end]]). A new AI app
  thread suggests the agent's starter messages. Files on the message go into the turn; images and
  published files that the turn makes go to the thread. A configured channel
  can also show "Continue Chat in Onyx", which opens the conversation as a web
  chat session. The copy keeps the text, files and final reasoning of each
  message, but no tool calls or sources.
- **An action that asks for approval** posts a card with Approve, Approve for
  this chat and Deny in a DM or a private answer. A question from the agent
  posts its options as buttons, or asks for a reply in the thread. Only the asker decides, and
  the answer continues in the thread ([[#slack-approvals-asker-only]]).
- **In a public channel, the answer uses only indexed documents that an
  anonymous user can see,** even when the asker has wider access. Federated
  Slack results do not follow this rule ([[#public-channel-anonymous-search]]).
  In a DM, a slash command, or a channel set to ephemeral replies, the answer
  uses the Onyx account for the sender's Slack email. The bot creates that
  account on first contact. When Slack gives no email, the answer uses the
  anonymous user's access. Users who report "the bot cannot see my documents"
  usually meet this rule. The asker of an ephemeral answer can click "Share with
  Everyone" to post it in the thread for the whole channel
  ([[#share-with-everyone-publishes]]).
- **A refusal is posted, not silent,** when the asker cannot use the channel's
  agent, a token budget is reached, the workspace is invite-only or
  domain-restricted, or no seat is free. A gated tenant or an expired license
  gets a "subscription has expired" reply.
- **Other failures are silent by default.** The status clears and nothing is
  posted. An operator can turn on an apology (`NOTIFY_SLACKBOT_NO_ANSWER`)
  or the raw exception text (`ONYX_BOT_DISPLAY_ERROR_MSGS`). Both are off when
  unset.
- **An admin** with the manage-bots permission adds a Slack app at Admin > Bots
  with a bot token and an app token. The API validates the tokens before it
  saves them. Socket Mode needs no public webhook URL. The admin then
  configures channels: the agent or document sets, tag-only or every message,
  ephemeral replies, an allowlist of users and groups, answer filters,
  follow-up tags, and standard-answer categories. The customer setup guide is
  `documentation/admins/getting_started/slack_bot_setup.mdx`.
- **An operator on GovSlack** sets `SLACK_API_URL=https://slack-gov.com/api/`
  (`configs/slack_configs.py`). The bot's Web API calls, the Socket Mode
  handshake and token validation then go to `slack-gov.com`. Hosts other than
  `slack.com` and `slack-gov.com` are ignored.

---

## Scope

This component owns the listener process and its tenant acquisition, the event
filters, the message and button handlers, the Block Kit replies, the Slack bot
and channel config records with their admin API and admin pages, and the
per-process message limiters (`SlackRateLimiter`, `check_message_limit`).

Its neighbours own:
- [[core-chat-loop]]: the turn that the bot runs in-process.
- [[standard-answers]]: the canned-answer match that runs before the turn.
- [[rate-and-usage-limits]]: token budgets. The bot only calls the check.
- [[federated-search]]: Slack as a live search source. It reads a Slack bot's
  tokens but is a separate feature.
- [[slack]]: the Slack connector. The bot imports some of its helpers.
- [CROSS-CUTTING.md: Who is the acting user](../CROSS-CUTTING.md#who-is-the-acting-user):
  the acting-user rules for Slack and the other surfaces.

---

## Architecture

```
SlackbotHandler, every 60 s: acquire_tenants         one socket client per
  _manage_clients_per_tenant                         (tenant_id, slack_bot_id)
process_slack_event                                  per event
  acknowledge_message                                ack first, or Slack retries
  _check_tenant_gated                                cloud gating, expired license
  action_routing / view_routing                      buttons and modals (handle_buttons.py,
                                                     handle_tool_cards.py)
  handle_assistant_thread_started                    AI app pane: suggested prompts
  handle_agent_session_stopped                       Slack Stop: stops every turn in the thread
  process_message                                    also the message shortcut
    prefilter_requests                               disabled bot, self, greetings,
                                                     subtypes, non-root thread replies,
                                                     check_message_limit
    get_slack_channel_config_for_bot_and_channel     by channel name, else default
    is_ignored_by_channel_config                     disabled, tag-only, thread replies
    build_request_details                            sender email via Slack API
    handle_message                                   handlers/handle_message.py
      allowlist gate, filters
      provision Slack user (invite, domain, seat)
      handle_standard_answers -> True: stop
      handle_agent_answer                          handlers/handle_agent_answer.py
        persona access check, check_token_rate_limits
        store_message_files                          files.py: message files as user files
        AnswerDelivery                               delivery.py: status, then one post
        run_thread_turn(live_parts)                  thread_turn.py; answer_view.py:apply_part
          FINISHED: final blocks, generated files
          AWAITING_APPROVAL: approval cards
          FAILED: NOTIFY_SLACKBOT_NO_ANSWER, ONYX_BOT_DISPLAY_ERROR_MSGS
```

**Process and tenancy.** `onyx/onyxbot/slack/listener.py` runs as its own
process (the supervisord `slack_bot` program, the Helm `slackbot` deployment). A
Cache lock per tenant (`OnyxRedisLocks.SLACK_BOT_LOCK`) lets one pod own a
tenant's sockets. Token changes and deleted bots reach the sockets only at the
next acquisition cycle. Until then `prefilter_requests` drops events for a
missing or disabled bot.

**Database sessions.** The bot holds no database session across a Slack API
call, the chat turn, the embedding model warm-up, or a socket client start.
Each step reads what it needs in a short session and then closes it. A write
opens its own short session; user provisioning reads and writes in one. ORM
rows that pass between steps are detached, so read a relationship inside the
session that loads the row. Passing a session
into `handle_agent_answer` or `handle_standard_answers` would hold a
connection for the whole LLM turn.
`backend/tests/external_dependency_unit/slack_bot/test_slack_bot_releases_db_connection.py`
checks the message, standard-answer and startup paths.

**Identity.** `handle_message` provisions every sender who passes the channel
filters and has a resolvable email
(`db/users.py:add_slack_user_if_not_exists`), before the answer path. Then
`handle_agent_answer` picks two identities. The search runs as the mapped
user or the anonymous user. Usage is charged to the mapped user, or to the
Slack service account (`get_or_create_slack_service_account`) when no user
matches. The service account gets GLOBAL budgets only, so a per-user
budget cannot silence the bot for every unmapped sender
([[rate-and-usage-limits#shared-principals-global-only]]).
[[#public-channel-anonymous-search]] is the trap.

**Sessions and context.** A Slack thread keeps one `ChatSession` for each
search identity and persona (`onyxbot/slack/handlers/handle_agent_answer.py:_resolve_chat_session`,
`db/chat.py:get_slack_thread_chat_session`). The session stores the thread ts
in `slack_thread_id` and sets `onyxbot_flow`, so it stays out of the web
sidebar. The owner must match exactly: a public-channel answer (anonymous)
never continues a session that ran with a user's access. A slash command gets
a new session with no thread. Each thread message that reaches the bot is one
turn whose saved user message is the message, prefixed with the sender's name
outside DMs (`build_turn_message`); the session history is the thread, and the
prompt cache holds across turns. The first turn of a session also carries the
earlier thread messages. Each turn records the ts of the newest Slack message
that the session took in (`remember_seen_message`, a cache key), and the next
turn carries the thread messages after it (`_earlier_messages`), such as
replies that a tag-only or private-answer channel did not answer. When the key
has expired or is missing, a continued session gets the whole thread again. A thread runs one turn
at a time: `onyxbot/slack/thread_turn.py:one_turn_per_thread` makes a later
message wait in this process, and `wait_until_session_idle` waits for a turn
that the web or an approval started. The message
carries `slack_context`, which lets the search tool run federated Slack search
when the persona's document sets link a Slack federated connector
(`tools/tool_implementations/search/search_tool.py:SearchTool._prefetch_slack_data`).
The turn prefers search when the persona has an enabled search tool and
`SearchTool.is_available` is true. Retrieval remains optional; the preference
does not guarantee a grounded answer. The empty-channel-search notice replaces
an answer only when a channel filter was applied, a recorded internal-search call
has `search_docs` present (including an empty list), and the answer has neither
citations nor top documents. Failed or skipped searches do not trigger this notice.

**Channel-only agents.** When an admin picks document sets instead of an agent,
`db/slack_channel_config.py:create_slack_channel_persona` creates a public
persona named with `SLACK_BOT_PERSONA_PREFIX`. Persona lists hide these by that
prefix. Deleting the channel config marks that persona deleted.

---

## Contracts and traps

1. `chat-route-depends-skipped` **Checks that are a `Depends` on the HTTP chat
   route do not run here.**
   `onyxbot/slack/handlers/handle_agent_answer.py:handle_agent_answer` runs
   `chat/process_message.py:handle_stream_message_objects` directly
   (`onyxbot/slack/thread_turn.py:live_parts`), so it skips the dependency
   chain on
   `server/query_and_chat/chat_backend.py:handle_send_chat_message`. It calls
   `check_token_rate_limits(usage_user)` inline for that reason.
   `check_api_key_usage` does not apply, because no API key is involved. Add a
   new chat-route check to `handle_agent_answer` before `run_thread_turn`,
   or accept it as web-only. Tests that drive `handle_agent_answer` on the
   shared database must patch the budget check, or budgets left by other suites
   fail them.
2. `public-channel-anonymous-search` **Public-channel answers search as the
   anonymous user.** `can_search_over_private_docs = message_info.is_bot_dm or
   send_as_ephemeral` in `handle_agent_answer` is the only switch, and for indexed documents the only
   lever is the `user` passed to `live_parts`. Do not pass the
   mapped user in a shared channel. It would post private document content
   where others can read it. Keep the persona access check on the mapped user,
   as it is: it decides who may use the channel's agent. Federated Slack
   results ignore `onyx_user`: the bot install's token and the channel-type
   rules in [[federated-search]] decide what they show.
3. `respond-ignores-ephemeral-flag` **`respond_in_thread_or_channel` ignores
   `send_as_ephemeral`.** The parameter is marked unused
   (`onyxbot/slack/utils.py:respond_in_thread_or_channel`). A non-empty
   `receiver_ids` posts one ephemeral message for each receiver, and an empty
   one posts publicly. Callers decide visibility only through `receiver_ids`.
4. `allowlist-gates-and-receives` **`respond_member_group_list` does two
   jobs.** `onyxbot/slack/handlers/handle_message.py:handle_message` uses it
   as an invocation gate before provisioning,
   so a sender who is not on the list gets no answer, not even for a tag or a
   DM. It is also the receiver list, so every answer goes ephemerally to each
   listed user. If no entry resolves, the bot is silent in that channel and
   logs an error. The admin API rejects an allowlist together with
   `is_ephemeral` (`server/manage/slack_bot.py:_form_channel_config`).
5. `default-channel-config-required` **The default channel config must
   exist.** `server/manage/slack_bot.py:create_bot` creates one with
   `is_default=True` and tag-only on.
   Channel lookup falls back to it
   (`db/slack_channel_config.py:fetch_slack_channel_config_for_channel_or_default`).
   If it is deleted,
   `onyxbot/slack/config.py:get_slack_channel_config_for_bot_and_channel` raises for
   every channel that has no config of its own. The delete endpoint does not
   block this. Lookup is by channel name, so a renamed Slack channel falls back
   to the default config.
   `onyxbot/slack/utils.py:recall_channel_name` keeps the name for 5 minutes, so
   that an ignored message costs no Slack call. An old name may only drop an
   untagged message, and never a reply in a thread where the bot answers. Before
   an answer, `onyxbot/slack/listener.py:_current_channel_config` asks Slack again.
6. `failed-turn-silent` **A failed turn is silent unless it returns `True`.**
   `handle_message` returns `True` only for an answer failure. Policy refusals
   post their own message and return `False`.
   `onyxbot/slack/listener.py:process_message` posts the
   apology only for `True` and only when `NOTIFY_SLACKBOT_NO_ANSWER` is on. An
   exception that escapes another way leaves the thread status set with no
   reply.
7. `display-error-msgs-leaks` **`ONYX_BOT_DISPLAY_ERROR_MSGS` posts raw
   exception text.** It is off when unset. When on,
   `onyxbot/slack/thread_turn.py:failure_text` puts the exception string into
   the thread, which can include tool arguments
   or document text. Keep it behind this flag.
8. `ack-before-work` **Acknowledge before any work.**
   `process_slack_event`, built by
   `onyxbot/slack/listener.py:create_process_slack_event`, calls
   `acknowledge_message` first, because Slack treats a slow ack as a dead
   bot. Slack never retries an acked event, so a crash after the ack loses it.
9. `block-payload-limits` **Block payloads have hard limits.**
   `onyxbot/slack/thread_turn.py:_finish` cuts the block list to 50.
   `respond_in_thread_or_channel` retries once without blocks that contain URLs
   when Slack rejects a posted payload.
10. `thread-follow-ups` **An untagged channel thread reply reaches the bot
    only in a thread it answered.** `onyxbot/slack/listener.py:prefilter_requests`
    passes it when `onyxbot/slack/thread_turn.py:bot_is_in_thread` finds the
    cache key that the bot's turns in that thread set, and sets
    `is_thread_follow_up`. The key holds the thread's session IDs for that bot
    and channel, so no thread reply reads `chat_session`, and a second bot in
    the channel does not take the reply. It expires 30 days after the bot's
    last turn there; after that, a reply needs a tag again. `handle_message` drops it
    when the channel sets `require_tag_in_threads` or `is_ephemeral`. Otherwise
    the tag-only and question-mark filters, and the citation postfilter, do not
    apply to it. The allowlist still does. Its turn gets
    `UNTAGGED_MESSAGE_INSTRUCTION`, and an answer of exactly `NO_REPLY` posts
    nothing but stays in the session.
11. `share-with-everyone-publishes` **"Share with Everyone" posts the asker's
    private answer publicly.** An ephemeral reply to one receiver searches with
    the asker's ACL ([[#public-channel-anonymous-search]]) and offers the button
    (`offer_ephemeral_publication` in `onyxbot/slack/blocks.py`).
    `onyxbot/slack/handlers/handle_buttons.py:handle_publish_ephemeral_message_button`
    rebuilds the answer and its sources from the asker's saved `ChatMessage`
    (`onyxbot/slack/thread_turn.py:saved_answer`) and posts them with
    `receiver_ids=None`. No access check runs for the channel
    audience. The asker's click is the only gate.
12. `answer-posted-at-the-end` **The bot does not stream; it posts the whole
    answer at the end.** `onyxbot/slack/delivery.py:AnswerDelivery` shows the
    turn's steps only as the thread status (`assistant.threads.setStatus`),
    then posts once, so a post-filter can still drop the answer. Do not add
    Slack streaming (chat.startStream): the product chose posted answers.
    There is no retry around the turn: a failed turn takes the failure path
    once. Slack's Stop (`agent_session_stopped`, needs that event in the
    manifest) shows while the agent session is `processing`;
    `AnswerDelivery` sets that with `agents.sessions.setStatus` on the first
    status and sets `active` when the turn ends, even if the step text failed;
    with only the older `assistant.threads.setStatus`, Slack showed "Stop isn't
    available for this agent". `handle_agent_session_stopped` stops every
    session in the thread's cache key ([[#thread-follow-ups]]), and anyone in
    the thread can stop it. The turn ends as
    `TurnOutcome.STOPPED` and posts nothing.
13. `slack-approvals-asker-only` **Approvals happen only in DMs and private
    answers, and only the asker decides.** `live_parts` passes
    `ApprovalMode.INTERACTIVE`; `prepare_chat_turn` turns it into
    `NO_APPROVER` for the anonymous user, so a shared channel never asks
    ([[#public-channel-anonymous-search]]). The button handler
    (`onyxbot/slack/handlers/handle_tool_cards.py`) resolves the clicker by
    Slack email and decides through
    `server/query_and_chat/chat_backend.py:decide_approval__no_commit`, the same
    function as the HTTP route. Anyone who does not own the chat gets a
    refusal. The continuation runs in the bot process
    (`dispatch_pending_chat_messages`) and is read from its stream buffer
    (`onyxbot/slack/thread_turn.py:continue_response`, which also keeps a
    repeated click from posting twice); its final answer is the saved message.
    A thread message while an approval waits gets the chat's
    `APPROVAL_PENDING` refusal.
    The agent's questions follow the same rule: `prepare_chat_turn` gives the
    question tool only to Slack turns of a signed-in user in a thread, so a
    slash command gets none: its answer has no thread to reply in. A single-choice
    question gets a button per option
    (`onyxbot/slack/handlers/handle_tool_cards.py`); other questions say to
    reply. The asker's next thread message answers every waiting question
    (`answer_with_reply`, called from `handle_agent_answer`), as a typed
    message does in the web chat. Both paths save through
    `server/query_and_chat/chat_backend.py:answer_questions__no_commit`,
    the same function as the HTTP route. App and browser offers are not shown.

---

## Decisions

- **Anonymous search in shared channels.** Slack channel membership does not
  match Onyx document ACLs, so a shared channel gets public documents only.
  The one exception is an ephemeral answer that its asker publishes.
- **The allowlist is a seat gate, not a content filter.** Each new sender
  takes a seat on first contact, so `handle_message` checks the allowlist
  before it provisions.

---

## Known issues

- **A private answer posts no files, and a continued private answer has no
  "Share with Everyone".** Files in a thread are public. The continuation
  after an approval has no publication context.
- **In-process limits are per process, not per tenant.**
  `onyxbot/slack/utils.py:check_message_limit` keeps one global counter, so on
  cloud one tenant's traffic can use up the limit for every tenant on that pod.
  It drops messages with no reply. `SlackRateLimiter` (`ONYX_BOT_MAX_QPM`, off
  by default) is also per process.
- **Federated Slack search may use another bot's token.**
  `SearchTool._prefetch_slack_data` picks the first enabled bot that has a user
  token, else the first enabled bot. It does not pick the bot that received the
  message.

---

## Dependencies

- [[core-chat-loop]]: a change to `chat/process_message.py:handle_stream_message_objects`, `dispatch_pending_chat_messages`, the stream buffer (`chat/stream_buffer.py:read_stream_chunks`) or the packet types (`server/query_and_chat/streaming_models.py`) reaches the bot with no change here. `onyxbot/slack/answer_view.py:apply_part` reads the packets; the final answer comes from the response future of a live turn and the saved message of a continued one.
- [[standard-answers]]: runs before the regular answer and can end the turn.
- [[agents-personas]]: the channel's persona sets the prompt, tools and document sets.
- [[access-control]]: the anonymous user's scope bounds public-channel answers.
- [[auth-and-identity]]: invite, domain and seat checks during provisioning.
- [[rate-and-usage-limits]]: the inline budget check.
- [[editions-and-gating]]: standard answers and seat checks load through EE fallbacks.
- [[multi-tenancy]]: tenant locks and the tenant context of each socket client.
- [[chat-persistence]]: bot turns and "Continue Chat in Onyx" sessions are normal `ChatSession` rows; `db/chat.py:duplicate_chat_session_for_user_from_slack` copies only sessions owned by no user, the anonymous user or the caller.
- [[slack]]: the bot imports helpers from `connectors/slack/utils.py` and `connectors/slack/source_operations.py`.

---

## Recipes

- `add-channel-setting` **Add a channel setting.** Copy `respond_to_bots`. Add the key to
  `db/models.py:ChannelConfig` and to
  `server/manage/models.py:SlackChannelConfigCreationRequest`, set it in
  `server/manage/slack_bot.py:_form_channel_config`, and read it where the rule
  applies (`prefilter_requests` reads `respond_to_bots`; most settings are read
  in `handle_message` or `handle_agent_answer`). Add the field to the forms
  under `web/src/app/admin/bots/[bot-id]/channels/`. List the current settings
  in the `ChannelConfig` TypedDict. The config is a JSONB column and existing
  rows lack the new key, so read it with `.get` and a default.
- `investigate-no-answer` **Investigate "the bot did not answer".** Read the `slack_bot` process log.
  A `process_message prefiltered` line means `prefilter_requests` dropped the
  event: check for a disabled bot, a thread reply with no tag
  in a thread the bot has not answered ([[#thread-follow-ups]]), or the
  message limit. A "not in
  respond_member_group_list" line is the allowlist gate
  ([[#allowlist-gates-and-receives]]). A raise from
  `get_slack_channel_config_for_bot_and_channel` means the default config is
  gone ([[#default-channel-config-required]]). No socket at all after a token
  change can mean the socket failed to start:
  `SlackbotHandler._manage_clients_per_tenant` stores the new tokens first, so
  it does not retry until the tokens change again. Set
  `NOTIFY_SLACKBOT_NO_ANSWER` to see answer failures in the thread.
- `investigate-private-doc-in-answer` **Investigate a private document in a
  channel answer.** Check these paths in
  order: the federated Slack lane ([[#public-channel-anonymous-search]]), a
  published ephemeral answer ([[#share-with-everyone-publishes]]), a chunk
  ACL that permission sync has not yet updated ([[permission-sync]]), and a
  connector that marks the document public.
- `run-listener-locally` **Run the listener locally.** Use the "Slack Bot" entry in
  `.vscode/launch.json`, or run `onyx/onyxbot/slack/listener.py` from
  `backend/`. Create a Slack app with Socket Mode on, add it at Admin > Bots,
  and wait up to one acquisition cycle for the socket to open.

---

## Verification

- Unit: `backend/tests/unit/onyx/onyxbot/`; `backend/tests/unit/onyx/onyxbot/test_slack_thread_turn.py` drives
  `run_thread_turn` against a scripted Slack client.
- External dependency: `backend/tests/external_dependency_unit/slack_bot/`
  (`backend/tests/external_dependency_unit/slack_bot/test_slack_tool_cards.py` parks a real turn and continues it from its
  buffer), and
  the budget order on every LLM entry point in
  `backend/tests/external_dependency_unit/server/`.
- Integration: `backend/tests/integration/tests/users/`, which covers Slack user
  deactivation.
- By hand, with a real Slack app: a tag in a public channel must cite only
  public documents, a DM must reach private ones, and a user who is not on the
  allowlist must get no answer.
