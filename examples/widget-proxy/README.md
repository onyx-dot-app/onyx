# Onyx widget proxy

A small server that sits between the [Onyx chat widget](https://docs.onyx.app/deployment/configuration/website_widget)
and Onyx. Use it when you want the widget on your site, but:

- you do not want an Onyx API key in your page, and
- you cannot use JWT passthrough (for example, on Onyx Cloud).

The proxy checks each request with **your** auth code, then calls Onyx with an API key that only the
proxy knows. It can also add per-user values to each chat, such as the user's ID in another tool.

```
Your page                          Widget proxy (this)                    Onyx
<onyx-chat-widget                  1. authenticate(): your code
  backend-url="https://proxy"  ──▶ 2. replace the token with the     ──▶  /api/chat/...
  tokenProvider = your token>         Onyx API key
                                   3. add per-user chat context
```

It has no dependencies. It needs Node.js 22.18 or later, which runs the TypeScript sources directly.

## How it protects your Onyx key

- **Fails closed.** The proxy rejects every request until you replace `authenticate()` in
  `src/hooks.ts`. If your code throws, the proxy rejects the request.
- **Forwards only the widget's endpoints**: create a session, send a message, read and resume a session,
  approve tool calls, answer questions, and give feedback. Every other path returns 404.
- **Sends only the fields the widget sends.** It drops anything else in a message, such as a model
  override. Only the proxy sets `additional_context` and `mcp_headers`.
- **Pins the agent.** Set `ONYX_AGENT_ID` and every chat uses that agent, whatever the page asks for.
- **Allows only your origins.** Browsers on other sites get a 403.

Every user of the proxy shares the API key's Onyx identity. Onyx sees one user, so the agent's
permissions and document access are the same for everyone. Chat session IDs are random UUIDs that only
reach the user who created them. The proxy does not check that a session belongs to the user who asks
for it.

## 1. Write your auth code

Open `src/hooks.ts` and replace `authenticate()`. It receives the request and the token that the page's
`tokenProvider` returned. Return `{ id }` for a signed-in user, or `null` to reject the request.

If your app already issues HS256 JWTs, use `examples/jwt-hooks.ts`: set
`PROXY_HOOKS_MODULE=./examples/jwt-hooks.ts` and `APP_JWT_SECRET`.

To add per-user values to each chat, implement `getChatContext(user)`:

- `additionalContext`: text the agent sees with each message, for example
  `The user's ID in our analytics tool is 123.` Onyx does not save it.
- `mcpHeaders`: headers that Onyx sends to the agent's MCP servers for this request, for example a
  short-lived token. Onyx does not save them.
- `requestHeaders`: headers that the proxy adds to the chat request to Onyx. An agent's
  [tool argument override](https://docs.onyx.app/overview/core_features/agents#tool-argument-overrides)
  or a plugin's [preset hook](https://docs.onyx.app/overview/core_features/plugins#preset-hooks) reads
  one with `{{header.Name}}`. The model does not see that argument, so it cannot change the
  value. Use this, not `additionalContext`, for a value that limits what a tool can read, such as the
  user's ID.

`examples/pendo-hooks.ts` shows `getChatContext` for an agent with Pendo's Agent Toolkit MCP server. It
sends the user's Pendo visitor ID in the `X-Visitor-Id` header. In Onyx:

1. Add the Pendo MCP server at `https://app.pendo.io/mcp/visitor/shttp`, with **Shared** access and
   the **Client credentials (machine to machine)** sign-in method. Use the token URL
   `https://app.pendo.io/oauth/v1/token` and the scope `mcp:tools mcp:resources`. Onyx then gets and
   renews the Pendo token itself, and the proxy sends no `mcpHeaders`.
2. Upload the plugin in `examples/pendo-plugin/` as a ZIP under **Plugins**. Publish it, share it with
   the organization, and set its install setting to **Required**, so that it also applies to the
   proxy's API key. Its [preset hooks](https://docs.onyx.app/overview/core_features/plugins#preset-hooks)
   set the `visitorId` argument of each Pendo tool that takes one to `{{header.X-Visitor-Id}}`. The
   model does not see that argument and cannot look up another visitor, whatever the user asks.
3. Add the Pendo integration to the widget's agent. In the agent's instructions, name the tool to
   call, such as `getSessionActivity`, and say that the Pendo tools return only the current user's
   activity. Without this, a model can guess tool names that do not exist, or answer a question about
   another user as if the empty result were that user's.

The plugin names Pendo's server `pendo`, so its presets apply only to the integration with that URL.
If your Pendo region uses another host, change the URL in `examples/pendo-plugin/.mcp.json` to match
the integration. To use one agent only, you can set the same values as
[tool argument overrides](https://docs.onyx.app/overview/core_features/agents#tool-argument-overrides)
of that agent instead of the plugin.

## 2. Set up Onyx

1. Create an agent for the widget, and note its ID.
2. Create an API key with the **Basic** role under **Admin > API Keys**.

## 3. Configure the proxy

| Variable | Required | Value |
| --- | --- | --- |
| `ONYX_API_URL` | yes | Onyx API base URL. Onyx Cloud: `https://cloud.onyx.app/api`. Self-hosted: `https://<your-onyx>/api`. |
| `ONYX_API_KEY` | yes | The API key from step 2. |
| `ALLOWED_ORIGINS` | yes | Comma-separated origins of the pages with the widget, such as `https://app.example.com`. |
| `ONYX_AGENT_ID` | no | The agent from step 2. Recommended. |
| `PROXY_HOOKS_MODULE` | no | Path to your hooks module. Default: `./src/hooks.ts`. |
| `PORT` | no | Default: `8787`. |

## 4. Deploy

The proxy is a plain Node.js server with a `Dockerfile`, so it runs on any host that runs containers or
Node.js. Put it on its own HTTPS domain, such as `https://chat-proxy.example.com`.

**Easiest: Render**

1. Copy this folder into a Git repository that you own as `widget-proxy/`, with your edited
   `src/hooks.ts`. `render.yaml` expects that folder name.
2. In [Render](https://render.com), choose **New > Blueprint** and select the repository. Set
   **Blueprint Path** to `widget-proxy/render.yaml`. Render looks for `render.yaml` at the repository
   root unless you set it.
3. Enter the values that Render asks for, then deploy.
4. Open `https://<your-service>.onrender.com/healthz`. It returns `{"status":"ok"}`.

**Other hosts**

- Any Docker host (Google Cloud Run, AWS App Runner, Fly.io, Azure Container Apps, Kubernetes): build the
  `Dockerfile` and set the variables from step 3.
  Example for Cloud Run: `gcloud run deploy onyx-widget-proxy --source . --set-env-vars ...`
- A plain server: install Node.js 22.18 or later, copy `.env.example` to `.env`, fill it in, and run
  `npm start`.

## 5. Point the widget at the proxy

Leave out `api-key`. Give the widget your user's token through `tokenProvider`:

```html
<script type="module" src="https://cdn.onyx.app/widget/1.1/dist/onyx-widget.js"></script>
<onyx-chat-widget id="onyx" backend-url="https://chat-proxy.example.com" agent-name="Assistant">
</onyx-chat-widget>
<script>
  // Called before every request, so return a fresh token.
  document.getElementById("onyx").tokenProvider = async () => getMySessionToken();
</script>
```

When the token is a JWT, the widget checks its `sub` before it restores a saved conversation after a
page reload. Call `widget.resetConversation()` when a user signs out or changes accounts without a
reload.

## Development

```bash
npm test            # node:test, no install needed
npm install && npm run typecheck
```
