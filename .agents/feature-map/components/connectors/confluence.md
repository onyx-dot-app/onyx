# Confluence

> The Confluence connector indexes pages and attachments from Confluence Cloud
> or Data Center, with page and attachment URLs as document ids. A mode sets
> its scope, and its client renews a rotating credential under the
> credential provider's lock.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE. EE syncs page and space permissions and Confluence groups
(`ee/onyx/external_permissions/confluence/`).

---

## User experience

An admin connects a Confluence site with an API token, a scoped token or an
OAuth sign-in. They then pick what to index: everything, some spaces, some pages
(optionally with their child pages), or a CQL query. Attachments are on by
default. The connector page breaks the indexed documents down by space and by
the configured pages. A configured space or page shows there also when no
document is under it.

When the site URL does not match the site an OAuth account was authorized for,
the form refuses it. A CQL query with its own `lastModified` filter or
`ORDER BY` fails validation, because each sync adds its own.

---

## Scope

This document holds the Confluence rules: the indexing modes, URL document
ids, the site binding, the credential renewal lock and the hierarchy
breakdown. Its neighbours own:
- [[connectors]]: the interfaces, typed config, binding and prune contracts.
- [[connector-capability-checks]]: the check runner. Confluence registers named
  checks, and its CQL check reports on the `cql_query` field.
- [[permission-sync]]: the EE doc and group sync, which call the Confluence
  gateway.

---

## Architecture

**Indexing mode.** `connectors/confluence/config.py:get_indexing_mode` picks one
mode from the config. The first set one wins: CQL query, then page ids, then
spaces, then everything. The form sends every tab's fields, so a config can
hold values for several modes. In page mode, the spaces count too: the scope is
their union. The CQL shape rules live in `connectors/atlassian_query.py`,
which Jira shares, so a change there reaches Jira too.

**Checkpoint.** `ConfluenceCheckpoint` holds only `next_page_url`. The connector
implements no `LoadConnector` or `PollConnector`. Its slim listing honors the
indexing start, so a prune also removes pages last changed before it
([[connectors#honor-time-window]]).

**Credentials.** Confluence is a `CredentialsConnector`. `load_credentials`
raises `NotImplementedError`. Before each API call the client reads the current
credential, renews it when that is due, and rebuilds itself when this or
another process renewed the token
(`connectors/confluence/source_operations.py:_OnyxConfluence._use_current_token`).

**Hierarchy breakdown.** `ConfluenceConnectorConfig.hierarchy_breakdown_sections`
lists every space plus the configured spaces and pages. Only fields of the mode
in use name nodes. A page node's raw id is the page URL, so
`hierarchy_node_key` maps it to the numeric page id the config uses. Space keys
match without case. A leaf page has no hierarchy node, only a document, so the
section allows a document to stand for a node (`nodes_can_be_documents`).

---

## Contracts and traps

1. `url-ids-reparsed` **Document ids are URLs, and re-index parses them.**
   `connectors/confluence/connector.py:ConfluenceConnector.reindex` extracts the
   page id with
   `connectors/confluence/config.py:extract_page_id_from_url`, which accepts
   `/pages/<id>/` and `pageId=<id>`. A failure that carries a bare page id can
   never be repaired. Pass the page URL as the failure id
   ([[connectors#failure-id-is-document-id]]).
2. `site-fields-are-identity` **`wiki_base` and `is_cloud` are IDENTITY
   fields.** They are part of every document id. A change re-indexes and prunes
   everything.
3. `loose-site-comparison` **Site URL comparison is looser than for other
   sources.** `connectors/confluence/config.py:ConfluenceCredentialBinding.comparison_values` drops a trailing
   slash, and on Cloud a trailing `/wiki`, because the connector strips the
   slash and adds `/wiki` to Cloud document ids. The OAuth site check
   (`connectors/confluence/config.py:ConfluenceCredentialBinding.validate_credential`) compares scheme and host,
   so an `http` URL does not match an `https` grant. The check passes when the
   credential records no `wiki_base`, so a token refresh must keep the site
   keys (`connectors/confluence/source_operations.py:_OAUTH_SITE_KEYS`): the
   refresh response does not return them.
4. `lock-only-the-renewal` **The credential lock covers the token renewal, not
   the calls.** `connectors/confluence/source_operations.py:_OnyxConfluence._current_credentials`
   takes it only when an OAuth token is due, because a renewal spends the
   refresh token. An API token never takes it. A call inside the lock stops
   every pair that shares the credential, and a killed run leaves the lock
   behind until its TTL ends. Runs that share a credential call Confluence at
   the same time, so each one waits out its own 429 in `_call_with_retries`.
5. `probe-builds-new-client` **`probe_site` builds a new client**
   (`connectors/confluence/source_operations.py:ConfluenceSourceOperations.probe_site`). The probe
   swaps the client's connection settings, and other threads may be using the
   cached client.
6. `mode-change-unknown-direction` **A mode change has no scope direction.**
   `connectors/confluence/config.py:confluence_planning_rule` reports UNKNOWN for a change between two modes
   other than everything, and for any change of the CQL query. The edit plan
   then has no recommendation and asks the admin to pick how to reconcile.
7. `cloud-spaces-use-v2` **Cloud space reads use the v2 API.** Atlassian removed
   the v1 space endpoints (HTTP 410). A scoped API token without the
   `read:space:confluence` scope falls back to v1, which Atlassian still serves
   to scoped tokens
   (`connectors/confluence/source_operations.py:_OnyxConfluence._can_fall_back_to_v1`).
   v2 permissions hold only ids. `get_cloud_space_permissions` looks up each
   user's email and each group's name, because group sync uses the name as the
   group id. A principal type that it does not know gives no access. Data Center
   stays on v1.

---

## Dependencies

- [[connectors]]: interfaces, typed config, binding and prune contracts.
- [[connector-capability-checks]]: runs the Confluence named checks.
- [[cc-pairs-and-creds]]: the Confluence Cloud OAuth flow stores
  `wiki_base` on the credential.

---

## Verification

- Unit tests: `backend/tests/unit/onyx/connectors/confluence/`.
- External dependency tests:
  `backend/tests/external_dependency_unit/connectors/confluence/`.
- Daily tests against a live site: `backend/tests/daily/connectors/confluence/`.
