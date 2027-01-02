# Onyx MCP Server

## Overview

The Onyx MCP server allows LLMs to connect to your Onyx instance and access its knowledge base and search capabilities through the [Model Context Protocol (MCP)](https://modelcontextprotocol.io/).

With the Onyx MCP Server, you can search your knowledgebase and
give your LLMs web search.

All access controls are managed within the main Onyx application.

### Authentication

Provide an Onyx Personal Access Token or API Key in the `Authorization` header as a Bearer token.
The MCP server quickly validates and passes through the token on every request.

For full functionality, scope the token to `read:search` and `write:chat` (which includes
`read:chat`). `read:search` covers every tool except `run_skill`, `ask_onyx` and the chat-history tables of
`query_metadata`, including the listings of indexed sources and document sets that a search may be
filtered by. `run_skill` and `ask_onyx` need `write:chat`, and the `skills` resource needs `read:chat`. An unscoped token
carries the user's full access, so prefer a scoped one.

OAuth-capable MCP clients can connect through the public web URL when `WEB_DOMAIN` is HTTPS (or HTTP on a loopback host). PAT and API-key authentication remain available.

### OAuth

Connect your OAuth-capable MCP client to `https://onyx.example.com/mcp/`. Onyx advertises the authorization server through the MCP authentication challenge. Sign in to Onyx, check the app and workspace, then approve access. The client handles token exchange and refresh.

Use HTTPS for `WEB_DOMAIN`. HTTP is allowed only for loopback development addresses. With an unsupported `WEB_DOMAIN`, the API server logs a warning and starts with OAuth off.

Apply the database migrations first. Cloud deployments need both the catalog and tenant migrations. Restart the API server, MCP server, primary worker, and Celery beat scheduler after deploying these changes.

Onyx supports public clients using authorization codes with S256 PKCE. Clients can register dynamically or use an HTTPS client metadata document. Client-secret and private-key authentication are not supported. Redirect URLs must match the registered URL exactly. HTTPS and loopback HTTP callbacks are accepted. Wildcards are not accepted.

Approval requires `read:search` and `create:user_api_keys` permissions. Every grant carries `read:search`, `read:chat` and `write:chat`, whatever scope the client requests. The app can search documents the user can access, query their metadata, use web search, open web pages, read the user's custom skills, and run the user's skills in new chats. Grants made before a scope was added keep their older scopes until the user reconnects. A chat turn of an OAuth token runs with no approver: actions that ask for approval are not offered to the agent (`approval_note` in the result tells the client), and the agent cannot ask the user questions. An OAuth token can only start new chats (`chat_session_id` is refused), its turns use the sandbox browser, never the user's Chrome, and they get no skill authoring tools, which need `basic` on the token. Existing document permissions and workspace policy still apply. The token cannot create API keys, approve other apps, or call unrelated Onyx APIs.

Consent requires a signed-in standard user, not a service account, PAT, or API key. Cloud users must remain active members of the approving workspace.

Access tokens expire after 15 minutes. Refresh grants expire after 30 days, even when refreshed. Reusing a consumed refresh token revokes the whole grant. Normal refresh leaves earlier access tokens valid until they expire.

Use **Connected apps** in user settings to disconnect an app. Disconnect revokes all tokens for that grant. Signing out of Onyx does not disconnect apps.

The MCP resource URL is always `WEB_DOMAIN/mcp/`. Set the same `WEB_DOMAIN` on the API server and MCP server.

The reverse proxy must expose these discovery URLs without requiring a session:

- `/.well-known/oauth-authorization-server/api/oauth-provider`
- `/.well-known/oauth-protected-resource/mcp/`

The provided nginx and Helm routes handle these paths. Authorization metadata is also available at `/.well-known/oauth-authorization-server` and `/.well-known/oauth-authorization-server/mcp` for older clients. These aliases return the same canonical issuer. Strict clients should use the issuer-specific discovery URL. The built Next.js server does not proxy discovery.

PostgreSQL stores hashed credentials and grants. The cache backend (Redis, or PostgreSQL with `CACHE_BACKEND=postgres`) stores short-lived consent requests and authorization codes. All API replicas must use the same database and cache.

Each refresh deletes the grant's expired access tokens. The primary worker deletes expired grants, with their tokens, once a day. The default cloud multiplier makes it eight days. Catalog cleanup removes client registrations idle for 90 days. Lite deployments run both cleanups from the API server. Authentication enforces expiry immediately and does not wait for cleanup. Refresh history remains until the grant expires.

#### Troubleshooting

- A 503 means an authorization dependency or client metadata fetch is unavailable. Do not treat it as successful authentication. Some clients may ask you to connect again after a failed refresh.
- Check that the discovery document's resource URL matches the MCP endpoint. Set the same issuer and resource configuration on every API and MCP replica.
- Blocked private destinations and invalid client metadata are rejected as invalid clients. Network fetch failures return unavailable. Check that the metadata URL is public and reachable when troubleshooting a 503.
- In local development, `DEV_MODE=true` forces MCP backend calls to port 8080. To use `API_SERVER_URL_OVERRIDE_FOR_HTTP_REQUESTS` with a different local port, run the MCP process with `DEV_MODE=false`.

### Default Configuration
- **Transport**: stateless streamable HTTP. No `Mcp-Session-Id`; any replica serves any request, so no sticky routing is needed.
- **Origin check**: a browser `Origin` other than `WEB_DOMAIN` or one in `MCP_SERVER_CORS_ORIGINS` gets a 403. Requests with no `Origin` pass.
- **Port**: 8090 (shares domain with API server)
- **Framework**: FastMCP with FastAPI wrapper
- **Database**: None (all work delegates to the API server)

### Architecture

The MCP server is built on [FastMCP](https://github.com/jlowin/fastmcp) and runs alongside the main Onyx API server:

```
┌─────────────────┐
│  LLM Client     │
│  (Claude, etc)  │
└────────┬────────┘
         │ MCP over HTTP
         │ (POST with bearer)
         ▼
┌─────────────────┐
│  MCP Server     │
│  Port 8090      │
│  ├─ Auth        │
│  ├─ Tools       │
│  └─ Resources   │
└────────┬────────┘
         │ Internal HTTP
         │ (authenticated)
         ▼
┌─────────────────┐
│  API Server     │
│  Port 8080      │
│  ├─ Token auth  │
│  ├─ Search APIs │
│  └─ ACL checks  │
└─────────────────┘
```

## Configuring MCP Clients

### Claude Desktop

Add to your Claude Desktop configuration (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "onyx": {
      "url": "https://[YOUR_ONYX_DOMAIN]:8090/",
      "transport": "http",
      "headers": {
        "Authorization": "Bearer YOUR_ONYX_TOKEN_HERE"
      }
    }
  }
}
```

### Other MCP Clients

Most MCP clients support HTTP transport with custom headers. Refer to your client's documentation for configuration details.

## Capabilities

### Tools

The server provides five read-only tools, and `run_skill` and `ask_onyx`. Each has a title and MCP annotations
(`readOnlyHint`; `openWorldHint` only on the web tools, `run_skill` and `ask_onyx`). A failed call returns
`isError: true` with a JSON `{"error": ...}` body as its text. A call that finds
nothing is a successful, empty result.

1. `search_indexed_documents`
Search the user's private knowledge base indexed in Onyx. Returns ranked documents with content and, when the source supplies it, `metadata` such as a Jira reporter or assignee. A result from an indexed document has a `uri` for the `document` resource, which holds the whole document. A live Slack result has none. The result is one JSON text block, with no `structuredContent` copy.

Pass `tags` (a list of `{"tag_key", "tag_value"}` pairs) to keep documents that match at least one pair.

Pass `agent` with an agent name to run the search as that Onyx agent. The search then applies the agent's knowledge scope (document sets, attached documents, start date) and its configured model. With `retrieval_only`, the search uses the agent's knowledge scope and calls no model. An unresolvable name returns an error listing the agents available to the user, so no lookup call is needed first.

`agent` and `document_set_names` are mutually exclusive. Explicit document sets replace an agent's knowledge scope rather than narrowing it, so passing both is rejected instead of silently returning out-of-scope results.

Pass `retrieval_only` to skip every LLM step (query expansion, filter detection, federated Slack search and document selection). The tool then calls `POST /search/raw` and returns up to 10 sections in retrieval order, each with up to 5 chunks of surrounding context on each side. `MCP_SERVER_SEARCH_RETRIEVAL_ONLY=true` turns it on for every search.

Filter values resolve on the search call, so clients do not need a lookup call first. `agent`, `source_types` and `document_set_names` are all validated: a value that does not resolve returns an error naming close matches, or the available values when there are few of them, rather than being dropped. A non-blank `time_cutoff` that is not an ISO 8601 date or timestamp fails too; a blank one means no time filter. A dropped filter would return a wider result set that looks correctly scoped, so these fail instead.

2. `search_web`
Search the public internet for current events and general knowledge. Returns web search results with titles, URLs, and snippets, with an output schema.

3. `query_metadata`
Exact counts and listings over the metadata of the user's accessible documents and over the user's own Onyx chat history (the chat `postgres_query` tool, through `POST /search/postgres-query`). Takes the same filters as that tool, plus `agent` to stay inside an agent's knowledge scope. Returns `{"result": text}`, with an output schema.

4. `open_urls`
Retrieve the complete text content from specific web URLs. Useful for fetching full page content after finding relevant URLs via `search_web`. Like `search_indexed_documents`, the result is one JSON text block with no `structuredContent` copy, because it holds full page text.

5. `run_skill`
Run one of the user's chat skills on a message, as one new chat turn through `POST /chat/send-chat-message` with a `skill` mention and `stream=false`. Pass `agent` to run the chat as that agent, resolved as for `search_indexed_documents`. Returns `answer`, `citations` (`number`, `title`, `url`), `files` (`name`, `title`, `mime_type`, `url`), `chat_session_id` and `chat_url`, with an output schema. Its annotations are not read-only and not idempotent, because the skill can use the agent's actions.

The skill name is checked against `GET /plugins/chat-skills`, the list of the chat `/` picker, so a wrong name gets the list. Chat also refuses a turn whose picked skill it cannot apply. An unknown name fails with the available names when there are 10 or fewer. A turn that stops for an approval or a question (a PAT caller) fails with `chat_url`, where the user continues it. The call to the API waits up to `CHAT_RESPONSE_WAIT_TIMEOUT_S` (1 hour), and the tool sends a progress notification every 15 seconds when the client sent a progress token, so a proxy does not close a silent response.

`files` holds each file that the turn published, at its last version. Its `url` is the artifact page in Onyx, which needs the user's login.

6. `ask_onyx`
Send one task to Onyx as a new chat turn, with no skill. It is for work in the user's connected apps and for files. It takes `message` and an optional `agent`, and shares its result, limits, progress notifications and errors with `run_skill` (`tools/chat.py:run_chat_turn`).

7. `read_resource`
Read a resource below by its URI, for clients that give their model only tools. The result is one text block with no `structuredContent` copy. A binary file and an unknown URI are errors.

### Resources

1. `indexed_sources`
Lists all document sources currently indexed in the tenant (e.g., `"confluence"`, `"github"`), plus `"ingestion_api"` once documents were sent through the Ingestion API. Use these values to filter results when calling `search_indexed_documents`.

2. `document_sets`
Lists the Document Sets accessible to the user. Use the returned `name` values with the `document_set_names` filter of `search_indexed_documents`.

3. `agents`
Lists the Onyx agents accessible to the user (`id`, `name`, `description`). Use a returned `name` with the `agent` filter of `search_indexed_documents`.

4. `skills`
Lists the chat skills that `run_skill` can run (`name`, `description`), built-ins included, from `GET /plugins/chat-skills`. Use a returned `name` as the `skill` of `run_skill`.

5. `document` (template `onyx://documents/{document_id}`)
The indexed text of one document, as JSON with `document_id`, `title`, `link`, `source_type`, `updated_at`, `metadata`, `content` and `truncated`. Take the URI from the `uri` field of a search result. The `document_id` is percent-encoded, because ids often hold `/`. Content over 100,000 characters is cut, and `truncated` is set.

A read calls `GET /document/content` with the caller's token. It applies the same document permissions as search. A document the user cannot search, a hidden document and an unknown id all return the MCP error `-32002` (resource not found), so a read does not show that a document exists. The server keeps no cache, and each read gets the current indexed text. The server does not support subscriptions, change notifications or argument completion. The template is not in `resources/list`, because the documents of a user are too many to list.

6. Skill files (`skill://<name path>/<file>`)
The user's custom skills, through the MCP Skills extension (SEP-2640) and `fastmcp.skills.SkillManifestProvider`. A client on protocol `2026-07-28` that declares the extension calls `skills/list` and `skills/get`. Every client also sees the files in `resources/list`. The name path is the skill name with `:` replaced by `/`, and the served `SKILL.md` has its `name` set to the last segment, as the extension requires. Every other file is served as stored, from `GET /plugins/chat-skills/files`, which OAuth tokens can call. Built-ins are not served: they are written for Onyx's agent, and `pptx` has a proprietary license. A skill whose path is inside another skill's path, or that the extension rejects (over 16 MiB or 512 files, or frontmatter outside the Agent Skills rules), is left out.

The server keeps each skill's manifest by version id, path and name, because a version's files do not change. A request still lists the user's skills through `GET /plugins/chat-skills`, so access changes apply at once. The files route returns the version it read: a skill that moved to another version after the listing is left out of that request and not cached, and a file read whose bytes no longer match the listed digest fails. A read of a resource that is not a `skill://` URI does not load skills.

The server also serves its own skills from `mcp_server/skills/`, the same for every caller and with any valid token. `skill://onyx/use-onyx/SKILL.md` tells the client's model how to search, work in connected apps and make files with Onyx. Paths there start with `onyx/`, a namespace that no custom skill can use. A client that does not load skills reads the guide with `read_resource`, as the server instructions say.

## Local Development

### Running the MCP Server

The MCP Server automatically launches with the `Run All Onyx Services` task from the default launch.json.

You can also independently launch the Server via the vscode debugger.

### Testing with MCP Inspector

The [MCP Inspector](https://github.com/modelcontextprotocol/inspector) is a debugging tool for MCP servers:

```bash
npx @modelcontextprotocol/inspector http://localhost:8090/
```

**Setup in Inspector:**

For PAT or API-key authentication:

1. Leave OAuth disabled in the client
2. Open the **Authentication** tab
3. Select **Bearer Token** authentication
4. Paste your Onyx bearer token
5. Click **Connect**

For OAuth, use the public frontend MCP URL, such as `http://localhost:3000/mcp/`. Start the frontend too, since it hosts the login and consent pages. Use the client's OAuth flow instead of pasting a bearer token.

`next dev` proxies discovery to `INTERNAL_URL` (default `http://localhost:8080`) and `MCP_INTERNAL_URL` (default `http://127.0.0.1:8090`). Set `WEB_DOMAIN=http://localhost:3000` for local OAuth. Production builds omit these discovery rewrites; nginx or Helm must route discovery.

Once connected, you can:
- Browse available tools
- Test tool calls with different parameters
- View request/response payloads
- Debug authentication issues

### Local Compose compatibility canary

The scheduled and manual workflow builds an isolated API/MCP stack with PostgreSQL, Redis, and shipped nginx routing. It probes only loopback URLs, not a shared deployment.

Run the same stack locally:

```bash
docker compose -p onyx-mcp-ci -f deployment/docker_compose/docker-compose.mcp-ci.yml up --build -d --wait --wait-timeout 300
python3 .github/scripts/check-mcp-compatibility.py --base-url http://localhost:18080
docker compose -p onyx-mcp-ci -f deployment/docker_compose/docker-compose.mcp-ci.yml down --volumes --remove-orphans
```

`MCP_CANARY_PORT` changes the loopback port. This canary checks discovery and auth challenges. It does not exercise the Next.js consent UI; its web placeholder returns 503.

### Health Check

Verify the server is running:

```bash
curl http://localhost:8090/health
```

Expected response:
```json
{
  "status": "healthy",
  "service": "mcp_server"
}
```

### Environment Variables

**MCP Server Configuration:**
- `MCP_SERVER_ENABLED`: Enable MCP server (set to "true" to enable, default: disabled)
- `MCP_SERVER_PORT`: Port for MCP server (default: 8090)
- `MCP_SERVER_CORS_ORIGINS`: Comma-separated browser origins (optional). The Origin check allows them in addition to `WEB_DOMAIN`, and accepts port patterns such as `http://localhost:*`. CORS allows only exact origins or `*`.
- `MCP_SERVER_SEARCH_RETRIEVAL_ONLY`: Run every document search with no LLM calls (default: false)

**API Server Connection:**
- `API_SERVER_PROTOCOL`: Protocol for API server connection (default: "http")
- `API_SERVER_HOST`: Hostname for API server connection (default: "127.0.0.1")
- `API_SERVER_URL_OVERRIDE_FOR_HTTP_REQUESTS`: Optional override URL. If set, takes precedence over the protocol/host variables. Used for self-hosting the MCP server with Onyx Cloud as the backend.
