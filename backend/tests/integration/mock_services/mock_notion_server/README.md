# Mock Notion server

A local stand-in for the Notion REST API and Notion's public-integration OAuth. Personal index tests use it
(plan: `personal-index-work/plans/notion.md`, PR N1). It models what the personal index needs:

- one workspace with members, pages, databases (data sources and rows) and blocks;
- member access per object (`full`, `edit`, `comment`, `view`, `none`), inherited by children;
- connections: one internal integration (admin token) and one public connection per member sign-in. A connection
  reads the pages shared with it and their descendants;
- the page picker: a member can share only objects where they have `full` access;
- runtime changes, faults, real 429s from token buckets, and call counters.

Each Notion behavior that nobody has checked against a live workspace has a switch (see Settings), so tests can cover
each possible answer.

## Run it

One worker: the state lives in the process.

```bash
cd backend/tests/integration/mock_services/mock_notion_server
uv run uvicorn mock_notion.app:app --port 9660
```

Or build the image:

```bash
docker build -t mock-notion backend/tests/integration/mock_services/mock_notion_server
docker run -p 127.0.0.1:9660:9660 mock-notion
```

The `/_mock` routes have no authentication. Publish the port on the loopback address only.

## Point Onyx at it

The Notion connector reads `onyx.connectors.notion.source_operations._NOTION_API_URL`. Onyx has no setting for it.

- In a test process: `with point_onyx_at_mock(url):` (`mock_notion/patch_onyx.py`).
- In a running Onyx (API server and every Celery worker): start it with
  `PYTHONPATH=<this directory> MOCK_NOTION_URL=http://localhost:9660`. `sitecustomize.py` patches the module at import.
  `route_new_processes_to_mock(url)` sets both for processes that a test starts later.
- OAuth needs no patch: set the integration's manual OAuth client to `{url}/v1/oauth/authorize` and
  `{url}/v1/oauth/token`, client ID `mock-notion-client`, secret `mock-notion-secret`, and
  `additional_params = {"owner": "user"}`.

## Notion API routes

| Route | Notes |
| --- | --- |
| `GET /v1/users/me` | The bot of the token: `bot.workspace_id`, `bot.workspace_name`, `bot.owner` (`workspace` for the internal integration, the member for a public connection). |
| `GET /v1/users` | Members, paged. |
| `POST /v1/search` | `filter.object` `page` or `data_source`, `filter.in_trash`, `sort` by `last_edited_time`, `query` (title), `start_cursor`, `page_size` (1 to 100). Only objects that the connection reads. |
| `GET /v1/pages/{id}` | 404 `object_not_found` for a database id, an object that is gone, or one the connection cannot read. A trashed page answers 200 with `in_trash: true`. |
| `GET /v1/databases/{id}` | With `data_sources`. |
| `GET /v1/blocks/{id}` | A page answers as `child_page`, a database as `child_database`. |
| `GET /v1/blocks/{id}/children` | Paragraphs, raw blocks from the corpus, then child databases and child pages. |
| `POST /v1/data_sources/{id}/query` | The rows of the data source, paged. |
| `GET /v1/oauth/authorize` | Needs `client_id`, `redirect_uri`, `response_type=code`, `owner=user`. Redirects at once with `code` and `state`; the pages shared come from `/_mock/oauth/next-grant`. |
| `POST /v1/oauth/token` | HTTP Basic client auth. JSON or form body (setting). `authorization_code` and `refresh_token` grants. A refresh rotates both tokens. A new sign-in of the same member keeps the connection (`bot_id`), replaces its shared pages and rotates its tokens. |

Errors use Notion's shape: `{"object": "error", "status", "code", "message"}`. A 429 or 529 has `Retry-After`.
IDs work with or without dashes. Timestamps have whole seconds (`...T12:00:00.000Z`).

## Control routes

| Route | Body | Use |
| --- | --- | --- |
| `POST /_mock/reset` | none | Empty workspace, default settings, no faults, no stats. |
| `POST /_mock/corpus` | `{"corpus": {...}}` or `{"generate": {...}}` | Replace the workspace (connections, faults and stats go too; settings stay). Returns a summary: `workspace_id`, `members`, `objects` (`id`, `kind`, `title`, `parent_id`, `in_trash`), `connections`. |
| `GET /_mock/state` | | The same summary. |
| `GET /_mock/settings`, `POST /_mock/settings` | partial settings | The fields given replace the current values. |
| `POST /_mock/oauth/next-grant` | `{"member_id", "page_ids": [], "deny": false}` | The page picker's answer for the next sign-in (FIFO). Refuses a page without full access. `deny` redirects with `error=access_denied`. |
| `POST /_mock/connections` | `{"kind": "internal"\|"public", "member_id", "shared_ids": [], "access_token", "refresh_token", "force"}` | Make a connection with no browser flow. Give `access_token` to use a known token string. `force` skips the full-access check. A new public connection of a member replaces the member's old one. |
| `GET /_mock/connections/{token}` | | The connection of any token it ever had. |
| `POST /_mock/connections/{token}/shares` | `{"add": [], "remove": [], "force": false}` | The member changes the shared pages in Notion. |
| `POST /_mock/members/{member_id}/access` | `{"object_ids": [], "level": "full"\|"edit"\|"comment"\|"view"\|"none"\|null}` | Change a member's access. `null` removes the explicit entry (inherit). |
| `POST /_mock/objects/{id}` | `{"title", "text": [], "in_trash", "delete", "move_to", "touch"}` | Edit, trash, delete (with descendants) or move (`move_to`: a parent id or `workspace`). Each edit bumps `last_edited_time`. |
| `POST /_mock/tokens/{token}/revoke` | | Every later call of the connection gets 401 `unauthorized`. |
| `POST /_mock/tokens/{token}/expire` | | The current access token expires now (401). A refresh still works. |
| `POST /_mock/faults` | `{"rules": [FaultRule]}` | Add rules. See below. |
| `DELETE /_mock/faults` | | Clear the rules. |
| `GET /_mock/stats?token=&member_id=` | | Calls per connection: `total`, `rate_limited`, `by_route` (for example `"GET /v1/pages/{page_id}": 3`), `calls` (`time`, `method`, `path`, `route`, `status`), and OAuth counts. `token` takes any token the connection ever had. |
| `POST /_mock/stats/reset` | | Zero the counters. |
| `GET /health` | | Liveness. |

### Corpus

```json
{
  "workspace": {"id": "<uuid>", "name": "Acme", "plan": "free"},
  "members": [{"id": "alice", "email": "alice@example.com", "name": "Alice"}],
  "databases": [{"id": "<uuid>", "title": "Tasks", "parent": "<page id or null>", "access": {}}],
  "pages": [
    {
      "id": "<uuid>", "title": "Root", "parent": null,
      "text": ["One paragraph block per string."],
      "blocks": [{"id": "<uuid>", "type": "toggle", "toggle": {"rich_text": []}, "children": []}],
      "properties": {},
      "access": {"alice": "full"},
      "in_trash": false,
      "last_edited": 1767000000
    }
  ]
}
```

A page's `parent` is a page, database (the page is then a row of its first data source), data source or block id, or
`null` for the workspace. A page whose parent is a block (a toggle, a column) is a child of that block. Ids are made
when missing; data source and paragraph ids are stable.

`generate`: `{"seed", "members", "top_pages", "depth", "children_per_page", "databases", "rows_per_database",
"paragraphs_per_page", "access_level", "plan"}`. Members are `member-0`, `member-1`, ... (`member0@example.com`).
Each member gets `access_level` on each top-level page. The same settings give the same ids.

### Fault rules

`{"token", "member_id", "path_regex", "method", "status": 429, "code", "retry_after_s": 1, "delay_s": 0, "count": 1}`

- Every field that is set must match. `token` takes any token the connection ever had.
- `status` 200 only waits `delay_s` (a slow answer, or a client timeout). Other statuses answer with that error after
  the delay. The default codes: 429 `rate_limited`, 529 `service_overload`, 401 `unauthorized`, 403
  `restricted_resource`, 404 `object_not_found`, else `internal_server_error`.
- `count` is how many calls the rule hits; `null` keeps it until `DELETE /_mock/faults`.
- Faults apply only to authenticated `/v1` calls, before the rate limits.

## Settings

| Setting | Default | Meaning |
| --- | --- | --- |
| `connection_follows_member_access` | `true` | A public connection reads an object only while its member can (live check L2). |
| `connection_per_user` | `true` | Each sign-in is its own connection. `false`: every public connection reads what any of them shares (live check L3). |
| `search_returns_descendants` | `true` | Search returns descendants of shared pages, not only the shared pages (L4). |
| `search_lag_s` | `0` | Search hides an object for this long after its share. |
| `search_omit_ids` | `[]` | Search never returns these ids (search is not a complete inventory). |
| `blocks_endpoint_for_pages_and_databases` | `true` | `GET /v1/blocks/{id}` answers for page and database ids (L6). |
| `token_body_formats` | `["json", "form"]` | Token endpoint body formats accepted (L5). |
| `access_token_ttl_s` | `null` | Token lifetime; `null` gives no `expires_in`. |
| `refresh_revokes_old_access_token` | `true` | A refresh ends the old access token. |
| `rate_limits_enabled` | `false` | Token-bucket 429s. |
| `connection_rps`, `connection_burst` | `null` (plan: free 3, business 10), `10` | Per-connection bucket. |
| `workspace_rps`, `workspace_burst` | `null` (none), `50` | Bucket that every connection shares. |
| `latency_ms` | `0` | Added to each `/v1` answer. |
| `oauth_client_id`, `oauth_client_secret` | `mock-notion-client`, `mock-notion-secret` | |

## Known differences from Notion

- No writes through `/v1`, no comments, no file uploads, no webhooks, no teamspaces.
- Rich text is plain `text` items unless the corpus gives raw blocks.
- Search ranks by creation time unless `sort` is set, and matches `query` against titles only.
- Notion's real rate limits, burst size and workspace limit are not published or not measured yet.
