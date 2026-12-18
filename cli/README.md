# Onyx CLI

[![Release CLI](https://github.com/onyx-dot-app/onyx/actions/workflows/release-cli.yml/badge.svg)](https://github.com/onyx-dot-app/onyx/actions/workflows/release-cli.yml)
[![PyPI](https://img.shields.io/pypi/v/onyx-cli.svg)](https://pypi.org/project/onyx-cli/)

A CLI for querying enterprise knowledge from [Onyx](https://github.com/onyx-dot-app/onyx). Includes an interactive chat TUI for humans and non-interactive commands for AI agents and scripts.

## Installation

```shell
pip install onyx-cli
```

Or with uv:

```shell
uv pip install onyx-cli
```

Standalone binaries for Linux, macOS, and Windows (amd64/arm64) are also attached
to each [`cli/v*` GitHub release](https://github.com/onyx-dot-app/onyx/releases?q=cli%2Fv).

## Setup

Run the interactive chat TUI — on first launch it will guide you through setup:

```shell
onyx-cli chat
```

This prompts for your Onyx server URL and personal access token (PAT), tests the connection, and saves config to `~/.config/onyx-cli/config.json` (or `$XDG_CONFIG_HOME/onyx-cli/config.json` if set). To reconfigure later, use the `/configure` command inside the TUI.

Environment variables override config file values:

| Variable | Required | Description |
|----------|----------|-------------|
| `ONYX_SERVER_URL` | No | Server origin or already-prefixed API base (default: `https://cloud.onyx.app`) |
| `ONYX_API_PREFIX` | No | API path prefix (default: `/api`); set to empty for direct backend access |
| `ONYX_PAT` | No | Personal access token for authentication (required if no config file) |
| `ONYX_PERSONA_ID` | No | Default agent/persona ID |
| `ONYX_STREAM_MARKDOWN` | No | Enable/disable progressive markdown rendering (true/false) |
| `ONYX_SSH_HOST_KEY` | No | Path to SSH host key for `serve` command |

## Usage

### Interactive chat

```shell
onyx-cli chat
onyx-cli chat --no-stream-markdown
onyx-cli chat --agent-name "Support Agent"
```

| Flag | Description |
|------|-------------|
| `--no-stream-markdown` | Disable progressive markdown rendering during streaming |
| `--agent-id <int>` | Agent ID to use for this session |
| `--agent-name <string>` | Agent name to use for this session (exact or unique substring; mutually exclusive with `--agent-id`) |

#### Tool approvals

Some tool calls need your approval before they run. The chat shows a card with
the tool name and its arguments. The request waits until you decide. It has no
time limit.

| Key | Action |
|-----|--------|
| `y` | Approve once |
| `a` | Approve for this chat, or for this command on a VM command's request. A request that asks each time has no `a`. |
| `n` | Reject |
| `d` | Show all arguments in full, or the short list again |
| `Up` / `Down`, `Enter` | Select and confirm an action |
| `Escape`, `Ctrl+C` | Stop the response while it runs |

The card shows at most 10 arguments and shortens long values. Press `d` to
read every argument before you decide.

The shortcuts work when the input is empty. After the decision, the card changes
to a one-line record: Approved, Approved for this chat, Approved for this command, Not approved,
Disabled, or No longer waiting. When the server continues the response, the
chat shows the rest of it.

While a request waits, the response is paused on the server. A paused response
cannot be stopped, so `Escape` and `Ctrl+C` do nothing to it; decide each
request instead. If you stop a running response while a request is open, Onyx
rejects the request, and the card shows that outcome. You can quit the chat and
decide later: when you open the session with `/resume`, the chat shows the
response with its card. If you send a message while the response waits, Onyx
refuses it: the chat keeps your message as a draft and shows the card. If the
connection to a running response drops, the chat connects to it again.

A request from a background agent names the agent, for example
`triage wants to run Create issue`. It does not pause the chat: you can send
messages while it waits, and its card stays after the response ends or stops.
After you decide, the chat shows the outcome and the agent's later requests.

#### Questions from the agent

The agent can ask you 1 to 4 questions when your answer changes its work. The
chat shows a card that asks each question in turn, with its choices and an
**Other** row. The response waits until you answer. It has no time limit.

| Key | Action |
|-----|--------|
| `Up` / `Down`, `Enter` | Select and confirm a choice |
| Type a choice's number, `Enter` | Choose that choice |
| `Enter` on **Other** | Type your own answer in the input, then press `Enter` |
| Type a reply, `Enter` | Answer every question of the response with your reply |
| `Escape` | Go back from **Other** to the choices |

After the last question, the chat sends your answers, and the card changes to
a record of them. A reply that you type shows as your message under the
record. If a tool call of the response also waits for approval, decide it
first. If you stop a running response before you answer, the record shows
**Not answered**. As with approvals, a waiting response cannot be stopped, and
`/resume` shows the card again. A background agent's questions name the agent,
for example `triage wants your answer`.

### One-shot question

```shell
onyx-cli ask "What is our company's PTO policy?"
onyx-cli ask --agent-id 5 "Summarize this topic"
onyx-cli ask --agent-name "Support Agent" "hello"
onyx-cli ask --json "Hello"
```

| Flag | Description |
|------|-------------|
| `--agent-id <int>` | Agent ID to use (overrides default) |
| `--agent-name <string>` | Agent name to use (exact or unique substring; mutually exclusive with `--agent-id`) |
| `--json` | Output NDJSON stream events instead of plain text |
| `--prompt <string>` | Question text (use with piped stdin context) |
| `--quiet` | Buffer output and print once at end |
| `--max-output <int>` | Max bytes before truncating (0 to disable) |
| `--approve <answer>` | Answer to tool approval requests when `ask` cannot prompt: `fail` (default), `reject`, `once`, or `session`. `session` approves for the chat, or for the command on a VM command's request |
| `--questions <answer>` | Answer to the agent's questions when `ask` cannot prompt: `fail` (default) or `skip` |

When a tool call needs approval and stderr is a terminal, `ask` shows the
request on stderr and prompts:
`[y] approve once / [a] approve for this chat / [d] show all arguments / [N] reject`.
The request shows at most 10 arguments and shortens long values. Answer `d` to
show every argument in full, then answer the prompt again. If the server ends
the request first, for example because the program that made the call ended,
the prompt ends and `ask` shows the outcome. `ask` ignores input that you typed
before the prompt showed. When the response continues after the answers, `ask`
follows it and prints the rest of the answer.
If you interrupt `ask` at a prompt while the response waits, `ask` exits with
code 11 without a decision. The request keeps waiting, and you can decide it in
another client, for example with `/resume` in `onyx-cli chat`. An interrupt
while the response still runs stops it.

Without a terminal, in CI, or with `--json`, `ask` never waits for input. It
uses `--approve` instead:

- `fail` rejects the tool call, prints the rest of the answer, and exits with
  code 10.
- `reject` rejects the tool call and continues the response without it.
- `once` and `session` approve every tool call in the response that needs
  approval.

If you set `--approve`, `ask` uses it on a terminal too. With `--json`, approval
requests appear as `tool_approval_request` and `tool_approval_resolved` events.
A `stop` event with `stop_reason` `awaiting_user` marks where the response
waits for the answers; the events of its continuation follow. They do not
repeat events that `ask` already printed.

When the agent asks questions and stderr is a terminal, `ask` shows each
question with its numbered choices on stderr and prompts, for a question with
three choices: `[1-3] choose an option / type your own answer / [Enter] no answer`.
Type a number to choose, or type your own answer. An empty answer tells the
agent that you have no answer. Without a terminal, in CI, or with `--json`,
`ask` uses `--questions` instead. Both values tell the agent that no one can
answer, so it continues with its own judgment:

- `fail` prints the rest of the answer and exits with code 12.
- `skip` prints the rest of the answer and exits normally.

If you set `--questions`, `ask` uses it on a terminal too. With `--json`,
questions appear as `tool_question_request` and `tool_question_resolved`
events.

### List agents

```shell
onyx-cli agents
onyx-cli agents --json
```

### List document sets

```shell
onyx-cli document-sets
onyx-cli document-sets --json
```

Pass the names to `onyx-cli search --document-set` to limit a search to those document sets.

### Serve over SSH

```shell
# Start a public SSH endpoint for the CLI TUI
onyx-cli serve --host 0.0.0.0 --port 2222

# Connect as a client
ssh your-host -p 2222
```

Clients can either:
- paste a personal access token (PAT) at the login prompt, or
- skip the prompt by sending `ONYX_PAT` over SSH:

```shell
export ONYX_PAT=your-pat
ssh -o SendEnv=ONYX_PAT your-host -p 2222
```

Useful hardening flags:
- `--host-key` (default `~/.config/onyx-cli/host_ed25519`)
- `--idle-timeout` (default `15m`)
- `--max-session-timeout` (default `8h`)
- `--rate-limit-per-minute` (default `20`)
- `--rate-limit-burst` (default `40`)
- `--rate-limit-cache` (default `4096`)

## Commands

| Command | Mode | Description |
|---------|------|-------------|
| `chat` | Interactive | Launch the interactive chat TUI (requires terminal) |
| `ask` | Agent / Script | Ask a question and print the answer to stdout |
| `agents` | Agent / Script | List available agents (ID, name, description) |
| `document-sets` | Agent / Script | List document sets you can search (ID, name, description) |
| `validate-config` | Agent / Script | Check CLI configuration and server connectivity |
| `install-skill` | Agent / Script | Install the Onyx CLI agent skill file |
| `experiments` | Agent / Script | List experimental features and their status |
| `serve` | Interactive | Serve the Onyx TUI over SSH |

### Global Flags

| Flag | Description |
|------|-------------|
| `--version`, `-v` | Print client and server version information |
| `--debug` | Run in debug mode (verbose logging) |

## Agent / Non-Interactive Use

When called without a TTY (e.g., by an AI agent or piped into another command), onyx-cli adjusts its behavior:

- **No subcommand**: prints help and exits 0 (instead of launching the TUI)
- **Results to stdout**, progress/errors to stderr
- **No ANSI codes** or interactive prompts
- **`ask` output truncated** to 50000 bytes by default; full response saved to a temp file. Use `--max-output 0` to disable.
- **`search` stdout stays valid JSON**: over the limit, whole results are dropped and a `truncation` object carries metadata plus the temp file path of the full response.

### Configuration

If a human has already run `onyx-cli chat` (which includes first-time setup), the CLI works out of the box — no additional setup needed. Environment variables can override the config file or serve as an alternative when no config file exists:

```shell
export ONYX_SERVER_URL="https://your-onyx-server.com"
export ONYX_PAT="your-pat"
```

### Exit Codes

| Code | Name | When |
|------|------|------|
| 0 | Success | Command completed |
| 1 | General | Unknown error |
| 2 | BadRequest | Invalid arguments |
| 3 | NotConfigured | Missing config/PAT |
| 4 | AuthFailure | Invalid PAT (401/403) |
| 5 | Unreachable | Server unreachable |
| 6 | RateLimited | Server returned 429 |
| 7 | Timeout | Request timed out |
| 8 | ServerError | Server returned 5xx |
| 9 | NotAvailable | Feature/endpoint doesn't exist |
| 10 | ApprovalRequired | A tool call needed approval and `ask --approve=fail` rejected it |
| 11 | ApprovalPending | `ask` was interrupted at an approval or question prompt; the request still waits |
| 12 | QuestionUnanswered | The agent asked questions and `ask --questions=fail` answered that no one can answer |

### Skill File

Install the bundled SKILL.md so AI coding agents can discover the CLI:

```shell
onyx-cli install-skill
onyx-cli install-skill --global
onyx-cli install-skill --copy
onyx-cli install-skill --agent claude-code
```

| Flag | Description |
|------|-------------|
| `--global`, `-g` | Install to home directory instead of project |
| `--copy` | Copy files instead of symlinking |
| `--agent`, `-a` | Target specific agents (e.g. `claude-code`; can be repeated) |

## Slash Commands (in TUI)

| Command | Description |
|---------|-------------|
| `/help` | Show help message |
| `/clear` | Clear chat and start a new session |
| `/agent` | List and switch agents (by ID or name) |
| `/model` | List and switch models |
| `/attach <path>` | Attach a file to next message |
| `/sessions` | List recent chat sessions |
| `/configure` | Re-run connection setup |
| `/connectors` | Open connectors in browser |
| `/settings` | Open settings in browser |
| `/experiments` | List experimental features and their status |
| `/quit` | Exit Onyx CLI |

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `Enter` | Send message |
| `Escape`, `Ctrl+C` | Cancel current generation |
| `y` / `a` / `n` | Approve once / approve for this chat or command / reject a tool call |
| `d` | Show all arguments of a tool call that waits for approval |
| `Up` / `Down`, `Enter` | Select and confirm an approval action or an answer to the agent's question |
| `Ctrl+O` | Toggle source citations |
| `Ctrl+D` | Quit (press twice) |
| `Scroll` / `Shift+Up/Down` | Scroll chat history |
| `Page Up` / `Page Down` | Scroll half page |

## Building from Source

Requires [Go 1.24+](https://go.dev/dl/).

```shell
cd cli
go build -o onyx-cli .
```

## Development

```shell
# Run tests
go test ./...

# Build
go build -o onyx-cli .

# Lint
golangci-lint run ./...
```

## Publishing to PyPI

The CLI is distributed as a Python package via [PyPI](https://pypi.org/project/onyx-cli/). The build system uses [hatchling](https://hatch.pypa.io/) with [manygo](https://github.com/nicholasgasior/manygo) to cross-compile Go binaries into platform-specific wheels.

### CI release (recommended)

Tag a release and push — the `release-cli.yml` workflow builds wheels for all platforms and publishes to PyPI automatically. `ods release cli` calculates and pushes the next tag for you:

```shell
ods release cli              # bumps the patch version
ods release cli --bump minor
ods release cli --version 1.5.0
ods release cli --dry-run    # computes the version, tags nothing
```

To do this manually:

```shell
git tag cli/v0.1.0
git push origin cli/v0.1.0
```

> [!IMPORTANT]
> `ods release` tags **`HEAD`**, not `main`, and does not check which branch you
> are on. Compare `git rev-parse HEAD` with `git rev-parse origin/main` first.
> Tagging from a stale branch publishes that branch under the new version.

The workflow builds wheels for:

- linux/amd64 manylinux
- linux/amd64 musllinux
- linux/arm64 manylinux
- linux/arm64 musllinux
- darwin/amd64
- darwin/arm64
- windows/amd64
- windows/arm64

### Manual release

Build a wheel locally with `uv`. Set `GOOS` and `GOARCH` to cross-compile for other platforms (Go handles this natively — no cross-compiler needed):

```shell
# Build for current platform
uv build --wheel

# Cross-compile for a different platform
GOOS=linux GOARCH=amd64 uv build --wheel

# Build a musllinux-tagged Linux wheel for Alpine/musl environments
GOOS=linux GOARCH=amd64 CGO_ENABLED=0 \
  ONYX_CLI_WHEEL_PLATFORM_TAG=musllinux_1_2_x86_64 \
  uv build --wheel

# Upload to PyPI
uv publish
```

### Build constraints

The release workflows build every wheel against
`tools/requirements/build-constraints.txt`, shared by `cli`, `tools/ods` and
`tools/ods-audit`. They pass it as `UV_BUILD_CONSTRAINT` with
`UV_REQUIRE_HASHES`, so the build environment (hatchling, `go-bin`, manygo and
their dependencies) is pinned and verified.

A plain local `uv build` resolves those dependencies freely. Set the same
variables to build against the pinned closure:

```shell
UV_BUILD_CONSTRAINT="$(git rev-parse --show-toplevel)/tools/requirements/build-constraints.txt" \
  UV_REQUIRE_HASHES=true GOTOOLCHAIN=local \
  uv build --wheel
```

`tools/requirements/build-constraints.txt` is compiled from its `.in` by the
`pip-compile` pre-commit hook, so `prek run pip-compile --all-files` refreshes
it. To upgrade a pinned build dependency, edit `build-constraints.in` and the
matching `[build-system] requires` in all three `pyproject.toml` files; the
`build-constraints-drift` hook fails if they disagree.

`go-bin` ships the Go toolchain used to compile the binary. Bumping Go means
moving it everywhere at once: the `go` directive in `go.mod`, `cli/Dockerfile`,
the `setup-go` and `GO_VERSION` pins across `.github/workflows/`,
`.devcontainer/Dockerfile`, the `go-bin` pin in all three `pyproject.toml` files
and in `tools/requirements/build-constraints.in`, and the compiled `build-constraints.txt`.

### Versioning

Versions are derived from git tags with the `cli/` prefix (e.g. `cli/v0.1.0`). The tag is parsed by `internal/_version.py` and injected into the Go binary via `-ldflags` at build time.

### Chat completion and cancellation

The interactive client keeps the current request active until the server confirms that
its session is idle. A STOP packet or a closed connection does not confirm a saved turn.
Temporary readiness failures keep Send blocked and retry. Unsupported or denied requests
stop polling and show an error. Session, agent, and model pickers remain available while Send is blocked.
Reopening the active session preserves its live messages and readiness check.
Failed drafts remain in the input.
The `ask` command confirms idle before naming the saved conversation.

Cancellation waits for the response ID before sending Stop. The request owns that ID,
so a delayed Stop cannot cancel a later turn. If acknowledgement never arrives,
cancellation closes delivery after ten seconds without sending an unscoped Stop.
For acknowledged runs, delivery closes after the bounded Stop request completes.
Session and response identities remain available after cancellation so the next message can continue from the cancelled turn.

A chat stream has no total time limit, because a turn can run for many minutes.
The server sends a heartbeat every 15 seconds. The client fails the stream after 2 minutes without data.
