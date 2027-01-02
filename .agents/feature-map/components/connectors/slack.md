# Slack

> The Slack connector indexes channel threads as one document per thread. It
> reads Slack only through its gateway, the one module that imports `slack_sdk`
> in the connector and its EE permission sync.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE. EE syncs channel membership as document readers
(`ee/onyx/external_permissions/slack/`).

---

## User experience

An admin connects a Slack bot token and picks channels to include or exclude,
by exact name or id, or by regex. The form can list the channels the token can
read, and the admin picks from that list. A picked channel is stored by id, so
it stays in scope after a rename. A typo in an exact include entry fails the
run with an error that names the unknown channel. Search returns one document
per thread. With EE permission sync, a thread is readable by the members of its
channel.

On an Enterprise Grid org, the admin can pick the Bot and Org Admin Tokens
method and add an Org Admin user token. Indexing then tries to add the bot to
every private channel in scope, so nobody has to invite it. A channel that
Slack refuses to add the bot to, and that the bot is not in, is skipped. A
rejected token or a connection error stops the adds for the rest of the
attempt.

When a later update finds a channel that the connector did not read before,
Onyx also indexes the older messages of that channel, in a separate run. This
covers a private channel that someone invites the bot to, and a private
channel that Onyx adds the bot to. The connector page lists the run under
**Pending backfills** until it succeeds.

---

## Scope

This document holds the Slack connector rules: thread document ids, the
channel filter, the checkpoint and the gateway. Its neighbours own:
- [[connectors]]: the interfaces, gateway and prune contracts.
- [[connector-capability-checks]]: the check runner. Slack registers named
  checks, including the readable-channel listing that fills the channel picker.
- [[permission-sync]]: the EE doc sync, which reads channel members through the
  gateway.
- [[slack-bot]]: the bot imports helpers from the connector's utils module and
  one model from the gateway, so a change there reaches the bot.
- [[federated-search]]: federated Slack search does not import this package. It
  is a false lead for a bug in indexed Slack documents.

---

## Architecture

**Document id.** `connectors/slack/connector.py:build_slack_doc_id` gives
`<channel_id>__<thread_ts>`. `reindex` parses it back and reads each thread
again with `conversations.replies`, after it applies the channel scope with
`channel_in_scope`.

**Checkpoint.** `SlackCheckpoint` holds the channel ids, a per-channel
completion map, and `current_channel_access`. The last field carries an
in-flight channel's readers across a checkpoint boundary, because `external_access`
is set on each document as it is yielded. `channels_to_join` holds the private
channels that the bot must be added to before the crawl reads them.
`only_channel_ids` limits a backfill run to the channels that are new on the
pair.

**Backfill of a new channel.** An update run reads a channel only over its
window. Slack is a `NewParentBackfillConnector` ([[connectors]]): the first
link of a channel node to the pair queues a backfill of that channel from the
indexing start. The node carries the channel's creation time, so a channel
that was created inside the run's window queues nothing. The backfill run
opens each channel by id when it gets to it, with one `conversations.info`
(`connectors/slack/connector.py:SlackConnector._backfill_channel_in_scope`),
with no channel listing, no Org Admin search and no add to a private channel.
One run reads at most `NEW_PARENT_BACKFILL_MAX_PARENTS` channels
([[connectors]]).
It joins a public channel that the bot is not in, as an update run does. A channel that the
connector read before this backfill existed has its link, so it gets none: its
older messages still need a Full Re-index.

**Org Admin adds.** With an Org Admin token, the first step of an attempt
that starts a new channel list searches the private channels of the bot's Grid
workspaces (`admin.conversations.search`). The bot's Grid workspaces come from
`connectors/slack/connector.py:list_token_teams`: `auth.teams.list` for an
install on the whole org, and the bot's own workspace from `auth.test` for an
app installed to one workspace of the org, for which `auth.teams.list` lists
none. Every Grid workspace lookup (validation, checks, metadata, doc sync) goes
through it. There is no search when the Org Admin sign-in gives no bot user id
or the bot has no Grid workspace
(`connectors/slack/connector.py:SlackConnector._org_private_channels_to_join`).
There is also none when **Channels** has only ids and the bot lists each one:
an id names one channel, so no private channel is missing. The search gets 20
channels for each request at about 20 requests a minute, so a complete search
is stored in the cache, by workspace list: for one hour, or for 10 times the
time that the search took, up to one day
(`connectors/slack/connector.py:_org_private_channels_ttl_seconds`). Index
attempts, the slim listing and other Slack connectors of the tenant on the
same workspaces read it. The search results go through `filter_channels` with
the listed channels
(`connectors/slack/connector.py:SlackConnector._channels_in_scope`). The
search leaves out archived channels and the filters see the names from the
search, which can be that old. So after an add the crawl and the slim listing
read the channel again
(`connectors/slack/connector.py:SlackConnector._add_bot_and_read_channel`).
The crawl skips a channel that is now archived or whose current name left the
filters. The slim listing leaves it out too, but with an exact (non-regex)
include list it raises, as it does for a selected channel that it cannot add
the bot to (`connectors/slack/connector.py:SlackConnector._slim_docs`). An attempt
that resumes a checkpoint keeps the saved channel list and does not search
again, so a channel created after that list waits for a new attempt.
`connectors/slack/connector.py:SlackConnector._move_to_next_channel`
adds the bot (`admin.conversations.invite`) when the crawl gets to a channel.
The slim listing does the same search and adds. The token gets its own
rate-limit keys in Redis.

**Channel filter.** `filter_channels` applies includes, then excludes. An exact
entry matches a channel id or name. A regex matches the name only.

**Errors for checks.** `connectors/slack/source_operations.py:slack_api_error_detail` chains a
`SlackApiError` to a `SourceApiError` that carries the request and Slack's
response body, so a failed check shows them as Error Details.

---

## Contracts and traps

1. `regex-timeout-narrows` **A regex timeout always narrows the scope.**
   `connectors/slack/connector.py:_channel_matches` counts a timed-out include regex as no match and a
   timed-out exclude regex as a match. A slow pattern never widens the scope.
2. `exact-includes-validated` **Exact include entries are validated, other
   entries are not.** An unknown exact include entry raises in
   `connectors/slack/connector.py:_validate_channels_exist`. A regex include that matches nothing and an
   unknown exclude entry are ignored. In the crawl, when an Org Admin token is
   set but its search did not complete, an unknown exact entry is only logged:
   it can name a private channel that the search did not get to. The slim
   listing still raises for it ([[#slim-lists-org-admin-channels]]).
   `connectors/slack/connector.py:channel_in_scope`, used by `reindex`,
   skips the include check.
3. `slim-ignores-start` **The slim listing ignores `start`.** A thread whose root is older than the
   indexing start is indexed through a newer broadcast reply, but the slim
   listing lists only the reply. `slim_listing_honors_indexing_start` is
   therefore `False`, and a prune lists every thread.
4. `variant-required` **Variant operations must name their variant.** Listing
   private channels needs `groups:read`, so `conversations.list` is a variant
   operation. A call without `variant=` raises `TypeError`
   (`connectors/source_operations.py:_enforce_variant_kwarg`).
5. `reindex-refuses-out-of-scope` **Re-index refuses out-of-scope threads**
   (`connectors/slack/connector.py:SlackConnector.reindex`). Archived channels, DMs and
   channels outside the crawl's filter fail, so a re-index cannot add a
   document that a crawl would not.
6. `org-admin-method-gates-token` **The method decides whether the Org Admin
   token is used.** An edit merges `credential_json`, so a token can stay after
   the admin picks Bot Token again.
   `connectors/slack/source_operations.py:org_admin_token` returns it only for
   the `org_admin` method or a credential with no method. The search always
   names the bot's workspaces: a search without `team_ids` covers the whole org.
   A refused add skips the channel, and a rejected token or a connection error
   (`SLACK_CONNECTION_ERRORS`) stops the adds for the attempt. In the crawl,
   neither raises, so a checkpoint cannot loop on one channel; the slim
   listing raises on a retryable error
   ([[#slim-lists-org-admin-channels]]). After a failed add, the bot can
   still be in the channel: a read that returns `is_member` keeps the channel,
   `channel_not_found` skips it, and another read error raises, as the read of
   a listed channel does. A channel that Onyx adds after the first full index
   is read from the attempt's window, and its older messages come from a
   backfill ([[#channel-node-only-when-read]]).
8. `slim-lists-org-admin-channels` **The slim listing lists the channels that
   the crawl indexes.** Pruning reads it, so a channel that it misses loses its
   documents. With an Org Admin token it adds the bot to the private channels
   that the bot is not in, so a channel that someone removed the bot from keeps
   its documents when the search and the add succeed. An Org Admin error after which a retry can succeed (a
   connection error, `ratelimited`, a Slack server error, an Enterprise
   migration error, an expired search cursor, or an HTTP 429 or 5xx response,
   in the sign-in, the search or an add) raises there, and so does a stop request before an add. So does an
   exact include entry that it cannot find, or that names a private channel
   that it cannot add the bot to, or that someone archived or renamed after
   the stored search. Otherwise a rejected token or a refused add
   leaves out what the crawl also leaves out, and pruning removes the
   documents of a channel that the bot is no longer in. After a failed add, the crawl
   and the slim listing still read a channel that the bot is in.
7. `channel-and-access-move-together` **A channel and its access change
   together.** `SlackConnector._move_to_next_channel` reads the next channel's
   access before it sets the channel, so a failed read cannot pair a private
   channel with the access of the channel before it.
9. `channel-node-only-when-read` **The crawl yields a channel's node only when
   it reads the channel.** The first link of the node to the pair queues the
   backfill of the channel's older messages
   ([[connectors#first-link-queues-parent-backfill]]). So the node goes out
   with the first page, after the join
   (`connectors/slack/connector.py:_get_messages` returns None for a refused
   join). A node for a channel that the bot cannot read yet would use up the
   signal. The backfill run skips a channel that Slack hides from the bot, an
   archived channel, a private channel that the bot left and a channel
   outside the filters, and does not fail: its request retries until a run
   succeeds. The run makes this check when it opens each channel
   (`SlackConnector._open_channel`), and not at its start, because a backfill
   can read for hours before a channel's turn. It also skips a channel that Slack hides before
   the read of its access or between two pages
   (`connectors/slack/connector.py:_backfill_channel_is_hidden`). An update
   run fails on a hidden channel and lists the channels again. The run joins
   a public channel that the bot is not in, because an update run joins it
   too and its node is linked: a skip would lose its older messages for
   good. Another read error raises, so the
   retry reads the channel. A backfill does not resume a checkpoint, so a
   failed one reads its channels again. A skipped channel loses its request
   ([[connectors#first-link-queues-parent-backfill]]).
10. `history-newest-page-only` **A run reads only the newest page of a
   channel in its window.** `conversations.history` returns the newest page
   of a time range first. The checkpoint stores the newest message of that
   page, and the next call asks for the messages after it, so it gets none
   (`connectors/slack/connector.py:SlackConnector._load_from_checkpoint`).
   A first index, a Full Re-index and the backfill of a new channel index at
   most `_SLACK_LIMIT` top-level messages of each channel. A change that
   reads every page must first put a bound on
   `SlackCheckpoint.seen_thread_ts`. It keeps each thread that the run has
   read, for all channels, and the runner fails an attempt whose checkpoint
   is larger than `CHECKPOINT_SIZE_LIMIT_BYTES`
   (`background/indexing/checkpointing_utils.py:check_checkpoint_size`):
   about 3 million threads.

---

## Dependencies

- [[connectors]]: interfaces, gateway and prune contracts.
- [[connector-capability-checks]]: runs the Slack named checks.

---

## Verification

- Unit tests: `backend/tests/unit/onyx/connectors/slack/`.
- Daily tests against a live workspace: `backend/tests/daily/connectors/slack/`.
- Tests against the live Enterprise Grid test org, in four setups (a workspace
  install and an org install, each with and without an Org Admin token):
  `backend/tests/daily/connectors/slack_grid/`. The read-only tests run when the
  Slack connector changes.
  `backend/tests/daily/connectors/slack_grid/test_slack_grid_org_admin_adds.py`
  adds a bot to a private channel and removes it again, so it runs on the daily
  schedule only.
