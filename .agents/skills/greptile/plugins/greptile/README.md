# Greptile

[Greptile](https://greptile.com) is an AI code review agent for GitHub and GitLab that automatically reviews pull requests. This plugin gives Claude Code, Codex, and Devin two ways to work with it:

- the **Greptile MCP server**, for reading PR and CLI reviews, managing review rules, and searching your organization's knowledge base
- the **Greptile CLI**, for reviewing your current branch before you open a pull request

## Setup

Nothing to install and no API key to create.

**Devin.** Install with `devin plugins install greptileai/skills#plugins/greptile`.

**MCP server.** Open the `/mcp` menu and authenticate **greptile**. Your browser opens [auth.greptile.com](https://auth.greptile.com); sign in and approve access. Claude Code stores and refreshes the tokens. In Codex, connect it from the plugin settings; in Devin, from Customize → MCPs.

**CLI.** Run `/greptile:login` once and sign in through the same OAuth provider. The CLI ships with this plugin, so there is no npm or Homebrew install to do — but it is a Node program, so Node must be on your machine. In Codex, ask it to sign in with the plugin's `login` skill.

The two sign-ins are separate: same Greptile account, same OAuth provider, but the CLI keeps its own credentials in `~/.greptile/auth.json` while Claude Code keeps the MCP tokens in its own store. Use whichever surface you need; you only have to sign in to that one.

## Commands

- `/greptile:review` - Review the current branch against its base. Accepts a base branch and free-text instructions ("focus on the auth changes").
- `/greptile:login` - Sign the CLI in to your Greptile account.

In Codex, these are the `review` and `login` skills.

## Tools

See the [MCP Tools Reference](https://www.greptile.com/docs/mcp/tools) for parameters and examples.

### Account and repositories

- `get_me` - Check which account you're using and which organizations you can access
- `list_repositories` - Find repository and namespace IDs by repository name
- `get_repository` - Look up a repository's name, hosting provider, and remote URL by ID
- `list_namespaces` - Look up namespace IDs for organizations, teams, and repositories

### Pull requests

- `list_merge_requests` / `list_pull_requests` - Find PRs by repository, source branch, author, or state
- `get_merge_request` - See a PR's comments and up to 10 recent reviews
- `list_merge_request_comments` - Find unaddressed Greptile comments on a PR or filter comments by date

### Code reviews and findings

- `list_code_reviews` - Find review IDs and statuses for a repository or PR
- `get_code_review` - Check a review's status or read its summary, findings, and citations
- `create_code_review` - Review a diff, a commit range, or a PR. Set `post: true` to publish the review on the PR.
- `list_findings` - Find issues by review, PR, or custom rule
- `search_greptile_comments` - Search comment text across your organization's PR and CLI reviews

### Custom rules

- `list_custom_rules` - Search rules by text, status, or namespace
- `get_custom_rule` - Read a rule and the evidence behind it
- `create_custom_rule` - Add a review instruction for your organization, a team, or a repository
- `update_custom_rule` - Edit a rule, change where it applies, or turn it on or off
- `delete_custom_rule` - Permanently delete a rule, including its child rules if it's a pattern

### Review settings

- `get_review_settings` - Check organization or repository settings, including inherited values
- `update_review_settings` - Change organization settings or turn reviews on or off for a repository

### Organization

- `list_members` - Find members by email or role
- `list_invitations` - Check for pending invitations by email or role
- `create_invitation` - Email an invitation to join the organization and any teams you specify
- `delete_invitation` - Revoke all pending invitations for an email address with one invitation ID

### Knowledge base

- `list_knowledge_bases` - Find repositories with published documentation and their namespace IDs
- `list_knowledge_base_documents` - Browse document paths in a repository's knowledge base
- `get_knowledge_base_document` - Read a Markdown document by path
- `search_knowledge_base` - Search a repository's docs for a term and see snippets with line numbers

### Analytics

- `list_analytics_filter_options` - Look up exact team names, repository names, and author logins for filters
- `get_analytics_overview` - Compare review metrics with the previous period and see repository rankings
- `list_analytics_findings` - Filter findings across reviews by severity, date, or whether they're addressed

## Example usage

- "Review my current branch with Greptile and fix what it finds"
- "Show me Greptile's comments on my current PR and help me resolve them"
- "What issues did Greptile find on PR #123?"
- "Search our knowledge base for how authentication works in this repo"

## Bundled CLI

`scripts/greptile.mjs` is the Greptile CLI, vendored from the published npm package
`greptile` (its `dist/greptile.js`, renamed only so Node reads it as ESM without a
sibling `package.json`). `scripts/greptile.version` records which release it is, and
CI verifies the file byte-for-byte against that version's npm tarball, so the copy
running here is the same one npm serves. Keep the versions in `.claude-plugin/plugin.json`,
`.codex-plugin/plugin.json`, and `.devin-plugin/plugin.json` in sync when releasing.

Because the CLI ships with the plugin, it updates with the plugin — not through
`greptile update`, `npm`, or `brew`. Any separate `greptile` you have installed is
untouched and unused by these commands, though both share your login at
`~/.greptile/auth.json`.

## Network access

This plugin registers no hooks. What it contacts:

- `api.greptile.com` — the MCP server, the CLI's API, and CLI telemetry
  (below).
- `auth.greptile.com` — OAuth sign-in, for both surfaces.
- `app.greptile.com` — link targets printed in review output.
- `127.0.0.1` — a loopback listener the CLI opens to receive the OAuth
  callback during `/greptile:login`, closed as soon as the redirect arrives.

### Telemetry

The bundled CLI reports anonymous usage events to `/v1/telemetry` on the same
host as its API. The events are lifecycle signals — `cli_first_run`,
`cli_login_started`, `cli_login_failed`, `cli_onboarding_started`,
`cli_skill_installed`, `cli_skill_updated`, `cli_review_blocked`,
`cli_update_completed` — carrying your install method, OS, architecture,
whether the run was interactive, and which agent surface it ran under. Nothing
else: no code, no repository or branch names, no file paths, no review content.
Event-specific fields are fixed values: `method`, `exit_code`, `reason`, the
version strings on an update, and the name of the Greptile-authored skill on
the two skill events.

Inside Claude Code and Codex the CLI is always non-interactive, so it cannot ask you to
decide and does not try. It falls back to **anonymous mode**: a random
`cli:<uuid>` stored in `telemetry.json`, no account token attached, and no
profile built on the other end. If you have separately opted in from a
standalone `greptile` on the same machine, that decision carries over here and
events are sent under your account instead.

To turn it off, any one of these is enough:

```sh
export GREPTILE_TELEMETRY_DISABLED=1   # or DO_NOT_TRACK=1
greptile settings set telemetry false  # standalone CLI
node "<plugin-root>/scripts/greptile.mjs" settings set telemetry false  # bundled CLI
```

`CI=1` also disables it, and a CLI pointed at a self-hosted Greptile sends no
telemetry at all.

### Downloads

One thing here fetches software, and this is it. When a review summary
contains a Mermaid diagram, the CLI renders it with
`mmdr`, a small standalone binary fetched on first use from
[github.com/1jehuang/mermaid-rs-renderer](https://github.com/1jehuang/mermaid-rs-renderer)
into `~/.cache/greptile/bin/`. The archive is checked against a SHA-256 pinned
per platform inside the bundle and is deleted rather than run if the hash does
not match; the download announces itself on stderr, and failing to get it
degrades the diagram to a link instead of failing the review. Setting
`GREPTILE_NO_AUTO_INSTALL=1` skips it. **`/greptile:review` already sets that
variable**, so the plugin does not download it — the code path is reachable
only if you invoke the bundled CLI yourself without it.

## Packaging for the OpenAI directory

The OpenAI directory takes a ZIP of the plugin. From the repository root, package a committed revision, including the bundled CLI, without repository-only files:

```sh
git archive --format=zip --output=/tmp/greptile-plugin.zip HEAD:plugins/greptile -- .codex-plugin/plugin.json .mcp.json assets scripts skills LICENSE README.md
```

`.codex-plugin/chatgpt-app-submission.json` holds the tool justifications and
test cases for the submission form.

## Documentation

See [greptile.com/docs/mcp-v2/overview](https://www.greptile.com/docs/mcp-v2/overview).
