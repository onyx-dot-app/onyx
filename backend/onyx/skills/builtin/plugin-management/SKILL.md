---
name: plugin-management
description: "Use this skill before you call search_plugins, suggest_plugins or request_connector_auth: when a plugin (an app such as Gmail, Jira or Slack) could do the user's task, when the user asks for a plugin, or when a plugin call fails to authenticate."
---

# Plugin management

Plugins connect Onyx to the user's apps. A plugin that is enabled in this chat has its functions in your plugin namespaces. The plugin directory also has plugins that this chat does not load: plugins that the user has not connected, plugins that only an admin can make available, and, for an admin, catalog plugins that nobody has set up.

## Find a plugin

Call `search_plugins` with provider names, product names or capability keywords. Combine several terms; plugins that match more terms rank first. Use the plugin directory for questions about plugins, not web search.

In a program, each plugin function returns a CallToolResult: read its fields from `structuredContent`, for example `result["structuredContent"]["plugins"]`.

Each result of `search_plugins` gives:

- `id`: pass it exactly to `suggest_plugins`.
- `state`: `connected`, `not_connected` (the user can connect it), `not_available` (an admin must make it available) or `not_set_up` (an admin can set it up).
- `enabled_in_chat`: it is connected and this chat uses it.
- `available_in_chat`: this chat loads it once the user connects it. A card can connect only such a plugin.
- `can_proactively_suggest`: you can suggest it without a request from the user.

## Suggest a plugin

`suggest_plugins` shows the user a card for each plugin that needs an action: Connect, Ask your admin, Manage, or Set up. A plugin that is connected and enabled in this chat gets no card. The conversation continues while the card shows. When the user connects a plugin, you are informed, and its functions join your plugin namespaces.

Use `intent: "required"` when the user asks for a plugin, or when the task needs a plugin that this chat does not load. A required suggestion fits a plugin with `available_in_chat: true`, and a plugin that is `not_available` or `not_set_up`.

Use `intent: "proactive"` to offer a plugin that the user did not ask for. A proactive suggestion fits when all of these are true:

- `search_plugins` gives `can_proactively_suggest: true` for it.
- The plugin clearly helps with the task that the user is working on now.
- One card is enough: suggest at most one plugin unprompted in a conversation turn, and finish the user's request with the tools you have.

A required suggestion names one to three plugins; a proactive one names one. Tell the user in one sentence why each plugin helps.

## Authentication errors

A plugin call that fails to authenticate gives a `connector_id`, a `link_id` and the missing scopes. Call `request_connector_auth` with these exact values. The user sees a sign-in card for that plugin. Continue with independent work while the user signs in; you are informed when the user reconnects, and then you call the failed function again.
