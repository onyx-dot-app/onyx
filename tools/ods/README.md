# Onyx Developer Script

[![Deploy Status](https://github.com/onyx-dot-app/onyx/actions/workflows/release-devtools.yml/badge.svg)](https://github.com/onyx-dot-app/onyx/actions/workflows/release-devtools.yml)
[![PyPI](https://img.shields.io/pypi/v/onyx-devtools.svg)](https://pypi.org/project/onyx-devtools/)

`ods` is [onyx.app](https://github.com/onyx-dot-app/onyx)'s devtools utility script.
It is packaged as a python [wheel](https://packaging.python.org/en/latest/discussions/package-formats/) and available from [PyPI](https://pypi.org/project/onyx-devtools/).

## Installation

A stable version of `ods` is provided in the default [python venv](https://github.com/onyx-dot-app/onyx/blob/main/CONTRIBUTING.md#backend-python-requirements)
which is synced automatically if you have [pre-commit](https://github.com/onyx-dot-app/onyx/blob/main/CONTRIBUTING.md#formatting-and-linting)
hooks installed.

While inside the Onyx repository, activate the root project's venv,

```shell
source .venv/bin/activate
```

### Prerequisites

Some commands require external tools to be installed and configured:

- **Docker** - Required for `compose`, `logs`, and `pull` commands
  - Install from [docker.com](https://docs.docker.com/get-docker/)

- **uv** - Required for `backend` commands
  - Install from [docs.astral.sh/uv](https://docs.astral.sh/uv/)

- **GitHub CLI** (`gh`) - Required for `stamp`, `run-ci`, `cherry-pick`, and `trace` commands
  - Install from [cli.github.com](https://cli.github.com/)
  - Authenticate with `gh auth login`

- **AWS CLI** - Required for `screenshot-diff` commands (S3 baseline sync)
  - Install from [aws.amazon.com/cli](https://aws.amazon.com/cli/)
  - Authenticate with `aws sso login` or `aws configure`

- **bun** and the project venv - Required for `docs generate` and `docs check`
  - Install the web dependencies with `cd web && bun install`
  - Create the venv with `uv sync --frozen`

- **Mintlify CLI** (`mint`) - Required for `docs check`
  - Install with `npm install --global mint`

### Autocomplete

`ods` provides autocomplete for `bash`, `fish`, `powershell` and `zsh` shells.

For more information, see `ods completion <shell> --help` for your respective `<shell>`.

#### zsh

_Linux_

```shell
ods completion zsh | sudo tee "${fpath[1]}/_ods" > /dev/null
```

_macOS_

```shell
ods completion zsh > $(brew --prefix)/share/zsh/site-functions/_ods
```

#### bash

```shell
ods completion bash | sudo tee /etc/bash_completion.d/ods > /dev/null
```

_Note: bash completion requires the [bash-completion](https://github.com/scop/bash-completion/) package be installed._

## Commands

### Choose a development command

| Task | Command | Lifetime |
|------|---------|----------|
| Frontend-only change with a healthy API already running | `ods web dev` | Foreground, stop with Ctrl-C |
| Run the API or model server from source | `ods backend api` or `ods backend model-server` | Foreground, stop with Ctrl-C |
| Run the application and its infrastructure | `ods stack up` | Background, inspect with `ods stack status` |
| Use a separate dataset and infrastructure | `ods --isolated stack up` | Background, inspect with `ods --isolated stack status` |
| Run a frontend build, test, or other package script | `ods web <script> [args...]` | Until the script exits |
| Run Onyx in Docker containers | `ods compose [profile]` | Docker-managed containers |
| Run Craft against the shared Firecracker dev cluster | `ods craft-dev api` and `ods craft-dev web` | Foreground, stop with Ctrl-C |

Source commands use the selected project's ports and environment. Shared
infrastructure is the default. `--project NAME` selects an existing project;
`--isolated` selects separate worktree infrastructure. Neither option copies data.
Keep container commands separate from source-process commands when troubleshooting.

Managed stacks and frontend attachment require macOS or Linux. On Windows,
`ods web dev` and `ods backend` use portable foreground launchers with configured
connection variables. They do not provide managed-stack ownership or attachment.

`ods env` updates connection variables from the selected project's running
containers. It fails without changing `.vscode/.env` if that project's Postgres
container has no published port.

### `compose` - Launch Docker Containers

Launch Onyx docker containers using docker compose.

```shell
ods compose [profile]
```

**Profiles:**

- `dev` - Use dev configuration (exposes service ports for development)
- `multitenant` - Dev configuration plus the `docker-compose.multitenant.yml` overlay (multi-tenant mode)

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--down` | `false` | Stop running containers instead of starting them |
| `--wait` | `true` | Wait for services to be healthy before returning |
| `--force-recreate` | `false` | Force recreate containers even if unchanged |
| `--tag` | | Set the `IMAGE_TAG` for docker compose (e.g. `edge`, `v2.10.4`) |

**Examples:**

```shell
# Start containers with default configuration
ods compose

# Start containers with dev configuration
ods compose dev

# Start containers in multi-tenant mode
ods compose multitenant

# Stop running containers
ods compose --down
ods compose dev --down

# Start without waiting for services to be healthy
ods compose --wait=false

# Force recreate containers
ods compose --force-recreate

# Use a specific image tag
ods compose --tag edge
```

### `logs` - View Docker Container Logs

View logs from running Onyx docker containers. Service names are available as
arguments to filter output, with tab-completion support.

```shell
ods logs [service...]
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--follow` | `true` | Follow log output |
| `--tail` | | Number of lines to show from the end of the logs |

**Examples:**

```shell
# View logs from all services (follow mode)
ods logs

# View logs for a specific service
ods logs api_server

# View logs for multiple services
ods logs api_server background

# View last 100 lines and follow
ods logs --tail 100 api_server

# View logs without following
ods logs --follow=false
```

### `pull` - Pull Docker Images

Pull the latest images for Onyx docker containers.

```shell
ods pull
```

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--tag` | | Set the `IMAGE_TAG` for docker compose (e.g. `edge`, `v2.10.4`) |

**Examples:**

```shell
# Pull images
ods pull

# Pull images with a specific tag
ods pull --tag edge
```

### `seed` - Manage local workspace examples

Use an existing account on a local single-tenant database with `DEV_MODE=true`.
Use `--status` to inspect examples as JSON without changing them.

```shell
ods seed all --user wenxi@onyx.app --status
ods seed chats --user wenxi@onyx.app --status
```

Omit `--status` to seed examples. Run the same command again to restore
missing examples and keep existing ones. Use `--reset` to rebuild a scope
with the selected preset, or `--clear` to remove it. Changing a preset also
rebuilds the selected scope. Refresh the browser after CLI changes.

Clear and reset keep records you edited, shared, or used elsewhere. To
discard title changes on private gallery chats, add `--include-modified`
to `--clear` or `--reset` for `chats` or `all`. This option still protects chats
with new messages, feedback, or settings changes. In Dev mode, open the
workspace menu to reset or clear all demos. Review the affected categories
and confirm. Local integration services have a separate teardown action.

- Choose `all` or one scope from `chats`, `projects`, `agents`, `automations`,
  `skills`, `integrations`, `plugins`, and `admin`. The `plugins` scope includes
  marketplaces. You can also call it `marketplaces`.
- Set `--preset` to `populated` (default), `large`, `degraded`, `restricted`,
  or `empty`. For example, use `--preset degraded` to exercise error states.
- The default `chats` preset returns the existing gallery IDs and counts.
  Clearing the gallery preserves chats you renamed, moved, or continued.

In Dev mode, choose **New mock chat** or run a demo automation once. The
local agent uses a text-only mock model. Ask for a table, code, a list, or
Markdown. Follow-ups stream through the chat API and stay in chat history.
**Mock LLM** identifies a local session. **Live LLM** means that sending
a message can use your configured provider and incur charges. This includes
regular gallery and project chats. Replay uses the saved answer.

Demo automations show upcoming runs but never register a schedule.
Connector sync reads built-in text documents.
These actions do not schedule jobs, index files, or use model keys.
The separate launch control on the Integrations page starts local
providers. Use its teardown control to stop them. Marketplace examples use
browser data so the server never needs to sync an example repository.

ODS uses the selected stack. For a local scratch database, set `POSTGRES_DB`
in the shell without stack flags. Shell values override `.vscode/.env`.

### `backend` - Run Backend Services

Run backend services in the foreground with environment loaded from
`.vscode/.env`. On first run, copies `.vscode/env_template.txt` to `.vscode/.env`
if the `.env` file does not already exist.

ODS retains terminal control and forwards line input through a pipe.
Programs that require terminal stdin or direct `/dev/tty` input need a separate launch.

Paid features need a license in the database. When `ONYX_DEV_LICENSE` is set, in
the shell or in `.vscode/.env`, `backend api` seeds it before the server starts.
`compose` reads it from the shell only and seeds it into the api_server once the
stack is healthy, except with `--infra`, with `--wait=false`, and for the
multitenant profile. With no license in the database Onyx runs as Community
Edition.

```shell
ods backend <subcommand>
```

**Subcommands:**

- `api` - Start the FastAPI backend server (`uvicorn onyx.main:app --reload`)
- `model-server` - Start the model server (`uvicorn model_server.main:app --reload`). `model_server` remains an alias.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--port` | Selected project's service port | Override the port to listen on |

Shell environment takes precedence over `.env` file values, so inline overrides
work as expected (e.g. `S3_ENDPOINT_URL=foo ods backend api`).

**Examples:**

```shell
# Start the API server
ods backend api

# Start the API server on a custom port
ods backend api --port 9090

# Start the model server
ods backend model-server

# Start the model server on a custom port
ods backend model-server --port 9001
```

### `craft-dev` - Run Craft Against the Firecracker Dev Cluster

Run a local Craft API and web server against the shared remote Firecracker dev
cluster, and work with your own sandbox VM there. The commands run the Python
launchers in `deployment/helm/dev` with `uv run`. That directory's
[README](../../deployment/helm/dev/README.md) has the full workflow.

A profile file holds the cluster facts: `--profile`, else `CRAFT_DEV_PROFILE`,
else `dev/craft-dev.yaml` in the onyx-internal checkout next to this repository.
kubectl always gets an explicit context. `--context` (or `CRAFT_DEV_CONTEXT`)
must be in the profile's `kube.allowed_contexts`.

```shell
ods craft-dev <subcommand>
```

**Subcommands:**

- `doctor` - Check AWS SSO, VPN egress, kube access, Telepresence, host agent mTLS, and the Alembic head. Changes nothing.
- `api` - Start the local API server. Needs `telepresence connect`. Arguments after `--` go to uvicorn.
- `web` - Start the local web server against the local API.
- `vms` - Show your VM.
- `skills push <dir>` - Put a local directory on a managed mount of your VM (`--mount`, `--wake`).
- `exec -- <command>` - Run a command in your VM as the sandbox user (`--wake`, `--cwd`).
- `logs` - Show the guest and agent lines of your VM (`--guest`, `--agent`, `--since`, `--tail`, `-f`).
- `reset` - Save your sessions, then stop your VM (`--force` skips the save).

The VM commands act only on your user: `--user`, else `CRAFT_DEV_USER`, else
`user.email` in the profile.

**Examples:**

```shell
ods craft-dev doctor
ods craft-dev api --port 8081
ods craft-dev web --port 8081
CRAFT_DEV_USER=me@example.com ods craft-dev skills push ./my-skills --wake
ods craft-dev exec -- ls -la /mnt/skills
```

Until an `onyx-devtools` release includes `craft-dev`, run it from source at the
repository root: `go -C tools/ods run . craft-dev doctor`.

### `stack` - Run the Local Dev Stack of a Worktree

Run the whole local dev stack from a source checkout without an editor:
Compose infrastructure, migrations, and the application services from
`.vscode/launch.json` as background processes. It is built for several agents
and worktrees on one machine.

The stack uses the same service specifications and process launchers as
`ods web dev` and `ods backend`. It does not invoke those commands through a shell.

```shell
ods stack <up|start|restart|stop|down|status|ls|prune|logs|plan> [flags]
```

By default, worktrees of one repository share Postgres, Redis, search, object
storage, and one active application checkout. Shared state and
the lifecycle lock live under `git rev-parse --git-common-dir`, in
`ods-stack-shared`. Running `up` from another checkout stops the previous
managed application processes before migrations, then starts the new code.
`status` reports the active checkout. Other lifecycle commands require that checkout.

Use `ods --own-data stack up` to run several checkouts at the same time, each
with its own data, on one set of shared servers (see **Own data on shared
servers** below). Use `ods --isolated stack up` for a full container set of the
worktree: its own Postgres, Redis, OpenSearch and object store, ports, and state under
`git rev-parse --git-path ods-stack`. Repeat this flag with status and shutdown
commands. Existing isolated datasets remain intact. On first shared startup,
ODS reuses a single existing legacy project. If several exist, choose one
with `ods --project NAME stack up`. Stop that legacy stack with `--isolated`
first. ODS remembers the selected project and never guesses between datasets.
Project ownership is durable. An explicit `--project` that conflicts with another
managed stack fails, including in isolated mode. Select a different project for
independent infrastructure.

Legacy discovery uses saved `ods stack` state. A setup created only with
`ods compose dev` has no such state. To keep its data, select its previous
Compose project explicitly before the first shared startup, for example
`ods --project onyx stack up` for an uncustomized checkout named `onyx`.
Shared startup saves that project for later commands. Until then, repeat
`--project NAME` with Compose and database commands. Existing volumes are not deleted.

For frontend-only diffs on macOS or Linux, prefer `ods web dev`. It starts the
frontend against a healthy managed API. It does not start containers, install
Python dependencies, run migrations, or start workers. Ctrl-C stops a preview
started by this command. If a matching frontend already runs in this checkout,
the command attaches to it, and Ctrl-C only detaches. The API keeps running.
Ctrl-C also cancels dependency installation or library builds during startup.
Restarting the API's stack can interrupt the
preview. OAuth callbacks retain the API's original web origin. Use the full stack
for backend changes and OAuth callback tests. `stack status` does not include
standalone frontend previews. Starting the full stack in the same checkout
replaces its preview with the managed frontend and retains its port.

Port leases live in `~/.local/share/onyx-dev/stack/ports.json`. A stack keeps
its ports while it runs. `stop` releases the application ports (web, API, MCP,
local model server and metrics) and keeps the infrastructure ports, because the
containers still bind them. `down` releases every lease. When shared mode adopts
a stopped legacy isolated stack, ODS releases that stack's leases first. A lease
of another stack is reclaimed when that stack's state is stopped or missing, none
of its process groups is alive, and, for a `*_HOST_PORT` lease, its Compose
project has no running container. A stack that does not run moves down to the
lowest free port from the preferred one (3000 for web, 8080 for the API). A leased
port that something else took is replaced on the next start, so read the status
again after a restart.

`up` takes the selected stack's lifecycle lock, so two agents running `up` at the
same time converge on one stack: the second waits and then finds everything
running. It then:

1. Creates `.vscode/.env` and `.vscode/.env.web` from the templates when they
   are missing, with placeholders blanked, and turns a symlinked env file into
   a worktree-local copy. It never prints or replaces a value.
2. Checks `uv`, `bun` and `docker`, runs `uv sync --frozen` and `bun install`
   when needed (`--skip-prepare` skips this step).
3. Leases the infrastructure and application ports, writes the Compose port
   variables, and runs `ods compose dev --infra` for this project without the
   model servers. It then starts the shared model server, or uses it if it
   already runs (see below).
4. Writes the infrastructure port variables to `.vscode/.env` (as `ods env`
   does) and checks migration state. Pending migrations stop managed application
   services before `alembic upgrade head`. If the database is already at head,
   unchanged healthy services keep running. Migrations use `POSTGRES_HOST=localhost`
   and the actual published Postgres port.
5. Reconciles the services: a service whose process is still the one started
   earlier and whose command and environment are unchanged keeps running;
   everything else is stopped and started. An interrupted `up` is finished
   by the next one.
6. Waits until the web server (`/api/auth/type`) and API server (`/health`)
   answer, then prints the status.

Services run in their own process groups with the shell, the launch
configuration's `envFile` and `env`, and the stack's hosts and ports on top
(`POSTGRES_HOST`, `REDIS_HOST`, `OPENSEARCH_HOST`, `MODEL_SERVER_HOST`,
`PORT`, `WEB_DOMAIN`, `INTERNAL_URL`, `MCP_SERVER_PORT`, `MCP_INTERNAL_URL`,
`MODEL_SERVER_PORT`). Each stack also names its auth cookie
`fastapiusersauth_<project>`, so logins to stacks on different ports of
`localhost` do not replace each other. Export `AUTH_COOKIE_NAME` in the shell
to choose another name for every service. `stop` signals only the groups it
started, checked by pid, group and start time, and waits for every descendant
to exit before it forgets a service. `down` also stops the Compose containers; volumes are kept.

**Own data on shared servers** (`--own-data`): every own-data checkout on the
machine uses one Compose project, `ods-servers`, with one Postgres, Redis,
OpenSearch and object store. Each checkout keeps its data there under the
names of its project, `data-<hash>-<directory>`:

| Server | Data of one checkout |
|--------|----------------------|
| Postgres | The database `data_<hash>_<directory>`. Migrations run in this database only |
| OpenSearch | Index names and search pipeline IDs that start with `data-<hash>-<directory>-` (`OPENSEARCH_INDEX_PREFIX`) |
| Redis | Three databases (application, Celery results, Celery broker), from database 16 up. The shared Redis has 256 databases |
| Object store | The bucket `data-<hash>-<directory>` |

The checkout also has its own ports, application processes, state under
`git rev-parse --git-path ods-stack-own-data`, and logs, as an isolated stack
has. ODS writes these settings (`POSTGRES_DB`, `OPENSEARCH_INDEX_PREFIX`,
`REDIS_DB_NUMBER`, `REDIS_DB_NUMBER_CELERY`,
`REDIS_DB_NUMBER_CELERY_RESULT_BACKEND`, `S3_FILE_STORE_BUCKET_NAME`) to
`.vscode/.env` with the ports, so tests and tools in the checkout use the same
data. A shared or isolated stack in the checkout removes each setting whose
value is the one that the own-data stack wrote, and keeps other values.

- The first own-data `up` starts the servers. Later ones use the running
  servers and never recreate a container, so the servers keep the images and
  settings of the checkout that started them. Use `--isolated` to test a change
  to the infrastructure containers.
- The servers raise the Postgres connection limit to 1000 and give Redis 256
  databases. A `minimal` stack holds about 40 Postgres connections, and each
  worker adds more, so about 25 `minimal` stacks or fewer `default` stacks
  fit. Past that, new connections fail with `too many clients`, and the
  services of the stack that starts last fail their health checks. Redis
  databases run out after 80 stacks, and `up` then fails with an error.
- `start` and `restart` need the servers that `up` records. After `down`,
  run `up` again.
- `stop` keeps the servers. `down` keeps the checkout's data, and stops the
  servers only when no other own-data stack uses them. Their volumes stay.
- The checkout takes three free Redis databases on the first `up` after `down`,
  and ODS empties them before use. The database, indexes and files stay until
  the servers' volumes are deleted. `prune --volumes` keeps both: it reports
  that an orphaned own-data stack kept its data, and it never deletes the
  volumes of the shared servers. Delete them by hand only when no own-data
  data is needed.
- An ODS without own-data support (older than this mode) does not know the
  servers. When the checkout that started them is removed, it can list them
  as orphaned, and its `prune --volumes` can delete their volumes. Use the
  same ODS version for all stacks on the machine.
- `ods --own-data db ...` uses the checkout's database on the servers. `compose`,
  `env` and `object-store migrate` refuse own-data checkouts, because these
  have no containers of their own.
- A backend without `OPENSEARCH_INDEX_PREFIX`, such as an older branch, uses
  index names without a prefix. Two such checkouts share their indexes.

**Profiles** (`--profile`):

| Profile | Services |
|---------|----------|
| `minimal` | Web Server, API Server |
| `default` | `minimal` plus the primary, light, beat, docfetching, docconversion, docprocessing and user_file_processing Celery workers |
| `full` | Every service in the `Run All Onyx Services` compound |

**Shared model server:** the model server holds no data, so every shared and
isolated stack on the machine uses one model server. It runs in its own
Compose project, `ods-model-server-<hash>`, on a leased port (9000 or the
next free port). The services of each stack use it for inference and for
indexing, so no stack runs an indexing model server. The stack's own Compose
project runs no model server.

- The first `up` that needs the server starts it, under the server's lock.
  Later `up` commands use the running server when it is healthy. A server
  that is not healthy gets the same health wait as a new one, and is
  created again only when the wait fails.
- The server keeps its port while stacks use it. When it starts again with
  no other user, it can move to a free port.
- `stop` keeps the server, because the stopped stack keeps its containers.
- `down` stops the server only when no other stack whose containers run uses
  it. `down --project` and `prune` follow the same rule. Like `ls`, this check
  skips a stack record that it cannot read. The stop keeps the server's model
  cache volume, so the next start does not download the model again. `ls`
  shows these volumes as an orphaned shared model server, and
  `prune --volumes` deletes them.
- The server runs the `edge` image, which is built from `main` and bundles the
  checkout's default embedding model. The release image (`latest`) can lack
  that model, and the model server then downloads it from Hugging Face on the
  first embed. When the server does not run, `up` pulls the current `edge`
  image and creates the server again. A failed pull keeps the cached image. A
  running server keeps its image until the last stack that uses it runs
  `down`.
- Set `ONYX_MODEL_SERVER_IMAGE` or `IMAGE_TAG` in your shell to run another
  image. The project name contains a hash of the image, so stacks share a
  server only when they use the same image.
- When you change model server code, use `--local-model-server`. The stack
  then runs the model server from the checkout, on its own leased port, and
  uses no shared server. Use `up` to change between the two modes. The Slack bot (`full` only) binds its metrics server to port 8000;
the stack never leases 8000 and skips the bot when the port is taken.

**Flags** (`up`, `start`, `restart`):

| Flag | Default | Description |
|------|---------|-------------|
| `--profile` | `default` | `minimal`, `default` or `full` |
| `--local-model-server` | `false` | Run the model server from the checkout instead of the shared model server |
| `--timeout` | `3m` | How long to wait for the services to become healthy |
| `--lock-wait` | `10m` | How long to wait for another lifecycle command on this worktree |
| `--stop-timeout` | `20s` | Grace period before a stale service is killed |
| `--skip-prepare` | `false` | Skip `uv sync` and `bun install` |
| `--json` | `false` | Print the status as JSON |

`--isolated` and `--own-data` are global options. Use the same one with status
and shutdown commands too, for example `ods --own-data stack down`. Without
them, commands use shared mode.

`status --json` reports the project, profile, phase (`preparing`, `infra`,
`migrating`, `starting`, `ready`, `degraded`, `stopped`, `failed`), the leased
ports, the URLs, each service with its state (`running`, `exited`, `skipped`),
pid, health and log path, `model_server` (the shared model server project
that the services use), for an own-data stack `servers` and `data` (the
settings above), and any errors. A service that exited or is
unhealthy also carries `log_tail`, the last lines of its log, so an agent can
read the failure from the status alone. Its exit code is 0 when the stack is
ready, 2 when it is not, and 1 when the worktree has no stack.

`up`, `start` and `restart` always print the status, also on failure. They
exit 1 when startup fails, including a missing tool, dependency installation,
Compose, migrations, or an exited required service. Migration diagnostics appear in `errors`.
They exit 2 when running services do not become healthy within `--timeout`.
They exit 3 when another lifecycle command still held the worktree lock after
`--lock-wait`; the printed status is then the last recorded one.
A service without a health check must stay alive for five seconds before the
stack counts as ready, so a crash on startup is reported rather than hidden.

**Find and stop old stacks:**

`ods stack ls [--json] [--all] [--orphaned]` lists every dev stack on the
machine, from any directory. It reads Docker, the project owner records in
`~/.local/share/onyx-dev/stack/projects`, the stack state in each repository's
Git directory, and the port leases. It takes no locks and changes nothing. If
Docker is unavailable, it prints a warning and lists the stacks from their saved
state.

| Status | Meaning |
|--------|---------|
| `orphaned` | No worktree owns the stack: its checkout or Compose directory is gone, or the directory is no longer a git worktree. For a shared model server or the shared servers: no stack uses it |
| `active` | Application processes run. For a shared model server or the shared servers: stacks use it |
| `app-stopped` | Containers run, and `ods stack stop` stopped the application |
| `infra-only` | Containers run, and no application process does |
| `stopped` | Nothing runs (with `--all`) |
| `stale-lease` | Port leases that no stack uses (with `--all`) |

By default `ls` shows stacks with a running process or container, and orphans
that left only Docker volumes. `--all` adds
stopped stacks, and `--orphaned` shows only orphaned stacks. `--json` prints an
array with the project, root, branch, mode, profile, phase, application and
container counts, web URL, age, status, leases, errors, and `next`, the command
that stops the stack. The text output prints the same command under the table.
A shared model server has the mode `model-server`, and the shared servers
have the mode `servers`. Each lists the projects of the stacks that use it in
`users`. Its `next` is empty while stacks use it, because the last of them
stops it. An own-data stack shows the containers of the shared servers. When
only the volumes of the shared servers are left, `ls --all` shows them as
`stopped`, and `prune` keeps them, because they hold the data of own-data
stacks. The exit code is 3
when `--orphaned` finds an orphan, and 1 when no source could be read.

`ods stack down --project NAME` and `ods stack stop --project NAME` work from any
directory, also when the checkout is gone. They find the project through its owner
record and saved state, or else through its Docker labels. They stop the recorded
processes, and `down` runs `docker compose -p NAME down` (volumes are kept),
releases the stack's port leases, and removes the owner record of an orphan. They
refuse a stack that still runs in an existing worktree unless you add `--force`.
They also refuse a shared model server or the shared servers while stacks use
them, unless you add `--force`. For an own-data stack, `down --project` leaves
the shared servers and keeps the data.
`ods stack prune` runs `down --project` for every orphaned stack after a
confirmation (`--yes` skips it). `--volumes` also deletes their Docker volumes,
after a separate confirmation. A removed worktree whose stack was already down
leaves only its volumes. `ls` shows it as orphaned, plain `prune` leaves it,
and `prune --volumes` deletes the volumes. Plain `prune` keeps the owner record
of a project with volumes, because that record is the only link from the
removed worktree to them. When Docker cannot list the volumes, `prune` keeps
every owner record. Docker keeps a volume that a container still uses, so
`prune --volumes` lists the volumes again and keeps the owner record if any is left.

`ods stack prune --idle 6h` also stops each isolated or own-data stack whose
worktree had no activity for 6 hours. Activity is the stack start, a Git operation in the
worktree (commit, checkout, add, rebase), a change to a modified or untracked
file, a deleted tracked file or directory, or a running coding agent (`claude`, `codex`, `opencode`, `cursor-agent`)
whose working directory is in the worktree. Ignored files, such as service
logs, do not count. ods finds agents through `/proc` on Linux and `lsof` on
macOS. If ods cannot find the agents, `prune --idle` fails and stops nothing.
If Git cannot read a worktree, prune warns and does not stop its stack.
After the confirmation and the stack lock, prune checks the activity again and
skips a stack that had activity since the listing. Shared stacks serve several
worktrees, so prune never stops them as idle. Idle stacks keep their volumes, also with `--volumes`, so `ods stack up`
in the worktree starts the stack again with its data. To prune on a schedule,
run `ods stack prune --idle 6h --yes` from cron or a systemd timer.

A tool can keep an agent process alive for days after its last turn, and that
process keeps the stack. With `--idle-agents 24h`, a running agent counts as
activity only if the worktree had an agent prompt or agent edit in the last 24
hours. The last of these also counts as activity when no agent runs. The
repo's agent hook (`.agents/hooks/pre_commit_on_stop.py`) records them in the Git
directory of the worktree. If it recorded none there, a running agent always
counts. An agent that does not run the hook is not seen in a worktree where
another agent ran it. A turn that runs longer than the duration with no edit
looks idle, so do not use a short duration. `--idle-agents` needs `--idle`.

`ods stack restart` clears the current worktree's `web/.next/dev` cache after
stopping the services. It then starts the services against the running infrastructure.
If the other stack mode runs a web server in this worktree, restart returns an
error before stopping services.

**Examples:**

```shell
# Start everything a feature branch needs
ods stack up

# Run this checkout beside other checkouts, with its own data on the shared servers
ods --own-data stack up
ods --own-data stack down

# The whole compound, as JSON for an agent
ods stack up --profile full --json

# Inspect, follow one service, and restart with a clean Next.js cache
ods stack status --json
ods stack logs api --follow
ods stack restart

# Stop the services and keep the containers, or stop both
ods stack stop
ods stack down

# See what a profile would run
ods stack plan --profile full

# List every stack on the machine, and stop the ones whose worktree is gone
ods stack ls --all
ods stack down --project fast-mode-93732ec3
ods stack prune

# Also stop isolated stacks with no work in their worktree for 6 hours
ods stack prune --idle 6h --yes

# Also ignore agent processes with no prompt or edit for 24 hours
ods stack prune --idle 6h --idle-agents 24h
```

### `object-store migrate` - Move a Dev MinIO's Files to the Object Store

The dev stack runs the object store (SeaweedFS) only: `ods compose dev` keeps
MinIO at zero replicas and points the app at the object store, and `ods env`
drops `S3_LEGACY_ENDPOINT_URL`. A checkout that used MinIO before the object
store still has its files in the `<project>_minio_data` volume. This command
moves them across once and leaves MinIO stopped, so the app writes to one
store only.

```shell
ods object-store migrate
```

It starts MinIO on a free port and retires it with the app's legacy copy, run
from `backend` with `.vscode/.env` loaded: every object is copied (a
multitenant checkout keeps its file records in tenant schemas), a quiet minute
confirms nothing still writes to MinIO alone, and the retired marker stops
running backend processes from using it. It then drops
`S3_LEGACY_ENDPOINT_URL` from `.vscode/.env` and stops MinIO. The infra stack
must be running (`ods compose dev --infra`). A failed copy leaves MinIO running
and `.vscode/.env` untouched, so fix the cause and rerun; `ods compose dev
--infra --down` stops it too.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--keep-minio` | `false` | Leave MinIO running afterwards |

### `web` - Run Frontend Scripts

On macOS or Linux, use `ods web dev` for a frontend-only change with a healthy API already running.
It resolves the selected project's managed API and starts Next.js in the foreground.
It fails if the API is unavailable. Start a full stack first in that case.
Keep the terminal open while testing. Ctrl-C stops a newly launched preview.
With a matching frontend already running in this checkout, the command attaches
instead. Ctrl-C then only detaches. The reused API keeps running in either case.
`stack status` reports stack services, excluding standalone previews.
On Windows, this command uses the portable foreground launcher and configured
API connection variables instead of managed API discovery and attachment.

Other scripts run from `web/package.json` without changing directories.
Build and test commands keep their package-script behavior.

```shell
ods web <script> [args...]
```

Script names are available via shell completion (for supported shells via
`ods completion`), and are read from `web/package.json`.

**Examples:**

```shell
# Start the Next.js dev server
ods web dev

# Run web lint task
ods web lint

# Forward extra args to the script
ods web test --watch
```

### `test` - Run Go tests

Run the ODS, CLI, or Terraform-provider Go tests without changing directories.
For frontend tests, use `ods web test`. Run backend tests with pytest.

```shell
ods test <suite|path> [args...]
```

The first argument is a suite name or a path inside a suite. A path selects the
suite that covers it, so you can pass a file straight from your editor. All
later arguments go to the suite's test runner.

| Suite | Aliases | Directory | Runner |
| --- | --- | --- | --- |
| `ods` | | `tools/ods` | `go test` |
| `cli` | | `cli` | `go test` |
| `terraform` | `tf` | `terraform-provider-onyx` | `go test` |
| `microvm` | | `microvm` | `go test` |

The Go suites run with `-race`, the same as `pr-golang-tests.yml`. A runner that
takes packages rather than files, such as `go test`, runs the package that holds
a file argument. `<file>::<TestName>` runs one test.

**Examples:**

```shell
# Run a whole module
ods test ods

# Run one package, one file's package, or one test
ods test tools/ods/internal/testsuite
ods test tools/ods/internal/testsuite/testsuite_test.go
ods test tools/ods/internal/testsuite/testsuite_test.go::TestResolveGoTargets

# Forward arguments to go test
ods test cli -run TestChat -v
```

### `coverage` - Measure Go Coverage Against a Baseline

Measure Go statement coverage per package and hold it against a committed
baseline, so coverage can go up but not down.

```shell
ods coverage <suite|module-dir> [flags]
```

The baseline is a `.coverage-baseline.yaml` at the module root recording each
package's floor. `--check` fails when a package drops below its floor, which is
what `pr-golang-tests.yml` runs on every PR. A floor is a coarse minimum, not
the last measurement: `--update` rounds each package down to a multiple of 5%
and leaves out a package below 5%. Run `--update` when a package crosses the
next 5% step.

The floors are the gate, but they are not always a good comparison: they go
stale, so the report shows gains the current change never made. Give `--base` a
commit and the report compares against the coverage snapshot of that commit
instead. A PR then sees only what it changed.

Coverage is measured per package with `go test -coverprofile`, so a package's
number counts only its own tests. That is a number the package's owner can act
on; a cross-package `-coverpkg` total would credit a package for statements its
own tests never assert on.

The suites are the same Go modules `ods test` knows: `ods`, `cli`,
`terraform` and `microvm`. A module directory such as `tools/ods` is accepted in place of a
suite name, which is what CI passes.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--check` | `false` | Fail when a package drops below its baseline floor |
| `--update` | `false` | Rewrite the baseline from this run |
| `--profile` | | Keep the coverage profile at this path (for `go tool cover`) |
| `--from-profile` | | Report from this coverage profile instead of running the tests |
| `--html` | | Render the profile as a browsable page at this path |
| `--markdown` | | Write the changed packages as a markdown table at this path, for a PR comment |
| `--tolerance` | `1` | Percentage points a package may drop below its floor without failing |
| `--base` | | Report against the coverage snapshot of this commit instead of the floors |
| `--publish` | `false` | Record this run as the snapshot of `HEAD` (needs AWS credentials) |
| `--snapshot-bucket` | `onyx-playwright-artifacts` | S3 bucket that holds the snapshots |

**Examples:**

```shell
# Report where each package stands
ods coverage ods

# Fail on a regression (what CI runs)
ods coverage ods --check

# Record today's numbers as the new floors
ods coverage ods --update

# Compare your branch against main (fetch first, so origin/main is current)
git fetch origin
ods coverage ods --base origin/main

# Keep the profile and browse the uncovered lines
ods coverage ods --profile /tmp/cover.out
go tool cover -html=/tmp/cover.out
```

#### Comparing against the base

A snapshot records the exact per-package statement counts of one commit. Each
snapshot is a YAML object in S3 at
`s3://<bucket>/coverage/<module>/<commit sha>.yaml`, where the module directory
keeps its shape with `/` replaced by `-`: `tools/ods` becomes `tools-ods`. Runs
on `main` and on `release/**` write them with `--publish`, which needs AWS
credentials, refuses a dirty tree, and only records a fully successful run.

`--base <commit-ish>` resolves the base commit first: the merge base of that
revision and `HEAD` when there is one, which is the fork point of your branch,
else the revision itself. That is what CI passes, where the given SHA is already
the base. The command then walks the first-parent history from the base, at most
25 commits, and reports against the first snapshot it finds. It logs the distance
when the snapshot is not on the base commit itself.

With a snapshot, the report column reads `Base` instead of `Floor`. Without one,
or when the revision cannot be fetched, the command prints a warning and reports
against the floors, which is the behavior without `--base`.

`--base` never changes what the check does. The committed floors stay the only
gate.

#### Raising the baseline

The gate never fails on an improvement, so a baseline goes stale as tests are
added. `ods coverage ods` reports how many packages have risen; commit the gain
with `--update` so the new level becomes the floor.

`pr-golang-tests.yml` runs `ods coverage <module> --check` for every Go module.
Without a baseline the tests still run and the report prints, but nothing is
gated. A module opts into the gate by committing a baseline, so `cli` and
`terraform-provider-onyx` join by running `ods coverage <suite> --update` once.

CI measures and reports in two steps. The first runs the check with `--profile`
and no AWS credentials: the test code comes from the PR, and a process can read
the environment it starts with. The second step gets credentials and reports
from that profile with `--from-profile`. A PR run adds `--base <base sha>`. A
merge queue run on `main`, and a push to a `release/**` branch, add `--publish`
instead, so the commit that lands gets its snapshot. A fork PR cannot assume the
AWS role, so it reads no snapshot and falls back to the floors. After this change
lands, run the workflow once by hand (`workflow_dispatch` on `main`) to publish
the first snapshots.

Against a base, a module without a baseline still reports what moved, so `cli`
and `terraform-provider-onyx` can now appear in the PR comment. The check still
gates nothing for them.

In CI, each module's `--markdown` report goes to the job summary, and its
`--html` page is uploaded as an artifact and published to the reports bucket.
One PR comment, updated in place, lists the modules where a package moved, each
with a link to its page.

Floors are rounded down to a multiple of 5%, and a package may sit `--tolerance`
below its floor without failing. That absorbs the jitter from suites that depend
on ports, timing or the runner image. The step is recorded as `step` in the
baseline file.

The package floors are the gate. The module total is reported with its delta
but never fails the check: a package added without tests, or a well-covered
package deleted, moves the total without any package regressing.

### `type-coverage` - Measure Type Coverage Against a Baseline

Measure type coverage per directory and hold it against a committed baseline.
Type coverage is the share of identifiers whose type is not `any`. Each type
cast (`x as T` or `<T>x`) and each non-null assertion (`x!`) also counts as one
uncovered item. `as const` and `as unknown` do not count, because they do not
override the checker.

```shell
ods type-coverage <checker> [flags]
```

The only checker is `typescript` (alias `ts`), which measures `web/`. Python is
not supported yet, because `ty` does not report types.

`ods web types:check` type-checks `web/` with the TypeScript 7 API. From the
same program, it counts the identifiers in each file. A type error fails the
command before the coverage is compared. The count does not include tests:
`tests/` and `__tests__/` directories, and `*.test.*` and `*.spec.*` files.
Tests are still type-checked. This command groups the files into directories
three levels deep, such as `src/app/admin`, and compares each directory with its
floor in `web/.type-coverage-baseline.yaml`. The flags and the baseline format
are the same as for `ods coverage`.

The default tolerance is `0`, because the measurement does not change between
runs. The TypeScript 7 API is marked unstable, so a TypeScript upgrade can move
the floors. After an upgrade, run `--update`.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--check` | `false` | Fail when a directory drops below its baseline floor |
| `--update` | `false` | Rewrite the baseline from this run |
| `--output` | | Keep the per-file counts as JSON at this path |
| `--markdown` | | Write the changed directories as a markdown table at this path, for a PR comment |
| `--tolerance` | `0` | Percentage points a directory may drop below its floor without failing |

**Examples:**

```shell
# Report where each directory stands
ods type-coverage ts

# Fail on a regression (what CI runs)
ods type-coverage ts --check

# Record the new floors after you remove `any` types
ods type-coverage ts --update

# Type-check and print the total only
ods web types:check
```

The `typescript-check` pre-commit hook runs `--check` when a `.ts` or `.tsx`
file in `web/` changes. `pr-quality-checks.yml` runs the same hook on every PR.

### `dev` - Devcontainer Management

Manage the Onyx devcontainer. Also available as `ods dc`.

Requires the [devcontainer CLI](https://github.com/devcontainers/cli) (`bun install -g @devcontainers/cli`).

```shell
ods dev <subcommand>
```

**Subcommands:**

- `up` - Start the devcontainer (pulls the image if needed)
- `into` - Open a zsh shell inside the running devcontainer
- `exec` - Run an arbitrary command inside the devcontainer
- `restart` - Remove and recreate the devcontainer
- `rebuild` - Pull the latest published image and recreate
- `stop` - Stop the running devcontainer

The devcontainer image is published to `onyxdotapp/onyx-devcontainer` and
referenced by tag in `.devcontainer/devcontainer.json` — no local build needed.

**Examples:**

```shell
# Start the devcontainer
ods dev up

# Open a shell
ods dev into

# Run a command
ods dev exec -- bun test

# Restart the container
ods dev restart

# Pull latest image and recreate
ods dev rebuild

# Stop the container
ods dev stop

# Same commands work with the dc alias
ods dc up
ods dc into
```

### `db` - Database Administration

Manage PostgreSQL database dumps, restores, and migrations.

ODS targets the selected project's exact Postgres or API container. It does not
fall back to a legacy container or another project's image. Local migrations use
the container's actual published Postgres port, overriding stale saved values.
An explicit `POSTGRES_HOST` stays an explicit network target. Dump, restore, and
drop reject network targets because these commands do not implement host clients.
An explicit project that conflicts with the host target also fails.
For migrations, an explicit loopback host and port are matched to their actual
managed database owner. Another checkout cannot bypass ownership checks by
specifying that owner's localhost port.

Database operations use the shared state and project locks. Mutating commands
refuse a project owned by another managed checkout. Drop and restore prompts
identify the selected project and container before changing data.
Stop managed services before running `ods db upgrade` or `ods db downgrade`.
Use `ods stack up` to check revisions and stop services only when an upgrade is pending.
Restore errors return failure. SQL restores stop at the first SQL error.
Dump and restore remove their temporary container files on success or failure.
Dump output names ending in `.sql` or `.dump` must match `--format`.

```shell
ods db <subcommand>
```

**Subcommands:**

- `dump` - Create a database dump
- `restore` - Restore from a dump
- `upgrade`/`downgrade` - Run database migrations
- `drop` - Drop a database

Run `ods db --help` for detailed usage.

### `openapi` - OpenAPI Schema Generation

Generate OpenAPI schemas and client code.

```shell
ods openapi all
```

### `docs` - Build and Check the Documentation Site

Build and check the Mintlify site in `documentation/`.

```shell
ods docs generate [--check]
ods docs check
ods docs connector-grid [--check]
ods docs combine <versions_dir> <out_dir>
```

- `generate` builds the files that are not in git: the logo and icon
  SVGs from `web/lib/opal`, and the public OpenAPI spec. Run it before
  `mint dev`. With `--check`, it only checks the SVGs and fails when one is stale.
- `check` runs the checks that CI runs: `generate`, then `mint validate` and
  `mint broken-links`.
- `connector-grid` writes `snippets/connector-grid.mdx` from the Supported
  Connectors navigation in `docs.json`. With `--check`, it fails when the
  snippet is stale.
- `combine` puts the `documentation/` tree of each release into one site.
  `<versions_dir>` has one folder for each release, named `vX.Y`. The newest
  release goes at the site root. Each older release goes under its `vX.Y/`
  folder and shows in the version picker. `<out_dir>` must not exist.

### `check-lazy-imports` - Verify Lazy Import Compliance

Check that specified modules are only lazily imported (used for keeping backend startup fast).

```shell
ods check-lazy-imports
```

### `check-getattr` - Forbids the getattr Builtin

Checks that backend Python code does not reference the `getattr` builtin, which
hides attribute access from the type checker. Genuinely dynamic lookups are
suppressed inline with `# ods: ignore[getattr]` plus a brief justification.
String literal contents and comments never match; replacement fields inside
f-strings are scanned as code.

```shell
ods check-getattr [paths...]
```

`--annotate` appends the ignore marker to every violating line (baseline maintenance).

### `fmt` - Format Sources

Also available as `ods format`.

#### `fmt tf` - Format Terraform

Rewrite Terraform files into the canonical HCL style. Also available as
`ods fmt terraform`.

```shell
ods fmt tf [paths...]
```

This applies the same formatter as `terraform fmt`, so the output matches
terraform byte for byte, but no terraform binary is needed. A file that does not
parse is reported and left alone.

Files and directories may be given to limit the run. With no arguments, the
whole repository is scanned. Vendored trees (`.terraform`, `node_modules`,
`.venv`) are always skipped.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--check` | `false` | Report unformatted files without rewriting them |

**Examples:**

```shell
# Format every .tf file in the repository
ods fmt tf

# Format one subtree
ods fmt tf deployment/terraform

# Report unformatted files, change nothing
ods fmt tf --check
```

The command exits non-zero when a file was rewritten or failed to parse, which
is how the `terraform-fmt` pre-commit hook gates a commit.

### `lint` - Run Linters

#### `lint tf` - Check Published Terraform

Check published Terraform modules for values that must stay internal. Also
available as `ods lint terraform`.

```shell
ods lint tf [paths...]
```

The modules under `deployment/terraform` are published, but they stay in sync
with the infrastructure Onyx runs. That makes it easy to carry an internal value
across by accident -- an office IP in a variable default is the case this check
was written for.

The check looks for objective patterns only:

| Rule | Fails on |
|------|----------|
| `access_key` | AWS access key ids (`AKIA…`, `ASIA…`) |
| `email` | Email addresses |
| `cidr` | Routable IPv4 CIDRs; private and reserved ranges pass |
| `account_id` | 12-digit values that look like AWS account ids |

It cannot screen for customer names, because listing them here would leak them;
that stays a review step.

Add a trailing `# public-safe: ok` comment to accept a specific line.

Files and directories may be given to limit the check. With no arguments,
`deployment/terraform` is scanned.

**Examples:**

```shell
# Check all published modules
ods lint tf

# Check one subtree
ods lint tf deployment/terraform/modules/aws

# Check a single file
ods lint tf deployment/terraform/modules/aws/vpc/main.tf
```

### `audit` - Audit Dependencies for Vulnerabilities

> **Install the `audit` extra first.** The scanner is about 50 MB, most of the
> download, so it ships as a separate `onyx-devtools-audit` wheel that provides
> the `ods-audit` binary. `ods audit` forwards to it and prints an install hint
> when it is missing.
>
> ```shell
> # Install alongside ods
> uv tool install 'onyx-devtools[audit]'
>
> # Or run it without installing (how CI runs the gate)
> uv run --with 'onyx-devtools[audit]' ods audit
> ```
>
> `ods-audit` takes the same arguments, so `ods audit --python` and
> `ods-audit --python` are the same command.

Scan the JavaScript (`bun.lock`) and Python (`uv.lock`) lockfiles via
[osv-scanner](https://github.com/google/osv-scanner) (vendored as a library, no
external binary required) and open GitHub Dependabot security alerts for known
vulnerabilities. With no selector flags, all sources are audited.

Accepted advisories are suppressed via an allowlist fetched from S3 at runtime
(`s3://onyx-internal-tools/audit/ignores.json` by default), so a release can be
unblocked without a code change. The command exits non-zero when an unignored
finding at or above `--fail-on` (default `critical`) remains, which is how it
gates deploys.

```shell
ods audit [--web] [--python] [--dependabot] [--format text[,json][,sarif]] [--fail-on critical|high|moderate|low] [--ignore-url s3://...]
```

`--format` takes a comma-separated list. The machine-readable formats (`json`,
`sarif`) are written to **stdout**, while the human-readable text report is
written to **stderr** when combined with one of them. This lets a single run
produce a SARIF file for upload *and* a readable report in the log: `ods audit
--format=sarif,text > audit.sarif` sends SARIF to the file and the report (plus,
when the gate fails, a runbook explaining how to resolve or suppress each
finding) to the terminal. A lone format always goes to stdout, so
`--format=sarif > audit.sarif` is unchanged. At most one machine-readable format
may be requested.

**Examples:**

```shell
# Audit everything; fail on unignored criticals
ods audit

# Only the Python lockfile
ods audit --python

# Emit a SARIF report (used by the nightly GitHub code-scanning job)
ods audit --python --format=sarif > audit.sarif

# SARIF to a file for upload, readable report to the log (used by CI gates)
ods audit --format=sarif,text > audit.sarif

# Every tracked bun.lock and uv.lock, not just the root and web ones
ods audit --all-lockfiles --web --python
```

#### Rust-built PyPI tools in images

The image scanner records the `uv` binary as the crates.io crate `uv`, but uv advisories are
filed on PyPI. `ods audit image` also matches each such crate as the PyPI package of the same
version. Add other tools of this kind to `pypiToolsFromCrates` in `internal/audit/image.go`.

#### Audit software installed outside package managers

Use `ods audit image IMAGE --sbom /path/in/image.cdx.json` for a required CycloneDX inventory.
ODS scans the inventory with pinned Grype and combines its findings with the OSV image report.
Docker must be available. Missing inventory, empty inventory, and scanner errors fail the audit.
Use `--sbom-only` when a job checks only software from supplemental inventories.
The same advisory exceptions, JSON/SARIF reports, and CVE alerts apply to both scanners.

Add `--sandbox-npm` to scan the installed npm packages in the sandbox container.
The runtime records the global tools, browser service and their installed dependencies
in `/opt/onyx/npm.cdx.json`. OSV must return a result for every name and version.
A missing inventory or incomplete scan fails the audit. The container inherits the
inventory from the runtime, so the gate checks it once. The browser update policy
applies only to Chrome.

Deployment applies update deadlines to the sandbox browser with `--update-policy s3://onyx-internal-tools/audit/updates.json`.
The backend's Playwright Chromium has no update deadlines. Its critical findings block a release like other backend findings.
PR audits and CVE collection scan vulnerabilities without reading update policy.
Missing or invalid policy fails deployment audits.
This state is separate from advisory exceptions. It records an emergency minimum and each release's first observation.
Routine updates warn after 24 hours and block after 72 hours. Emergency minimums block immediately.
Stale upstream observations warn without resetting recorded deadlines.
Image scans leave freshness checks disabled unless `--update-policy` is supplied.
`ods audit gate` applies the same deadlines to the sandbox browser.

CVE Tracking owns policy observation and S3 writes. Its manual `minimum` input raises Chrome's emergency minimum.
It saves this minimum before upstream discovery, preserving release timestamps even if discovery fails.
It checks main and supported release branches. Update Browsers opens or updates pin PRs for stale branches.
On the same branches, it updates the backend's Playwright pin when a newer Playwright release bundles a newer Chromium.
CI builds the audit binary from source. Installed ODS commands receive these features through the normal devtools release.

#### Audit the Craft Firecracker guest kernel and Firecracker

A scanner cannot read a bare `vmlinux` or the Firecracker binaries.
`ods audit craft-fc` reads the `KERNEL_TAG` and `FC_VERSION` pins in
`deployment/craft-fc/Dockerfile.artifacts` and matches them against advisory feeds:

- The guest kernel is an `amazonlinux/linux` tag: the AL2023 kernel package source
  (`kernel6.18-<version>`) or a `microvm-kernel` tag. Each Amazon Linux 2023 advisory (ALAS)
  for the same kernel series, fixed in a newer package than the pin, is a finding.
- Firecracker is matched against the GitHub security advisories of `firecracker-microvm/firecracker`.

The allowlist, report formats and `--fail-on` work as for `ods audit image`.
A feed that cannot be read fails the command. Set `GH_TOKEN` to raise the GitHub API rate limit.

```shell
ods audit craft-fc --fail-on=high
```

#### Checking a release branch before a tag

`ods audit gate` scans the checked-out branch before a release. It checks
the lockfiles, Dependabot alerts, pinned Actions, web and model server bases,
and the backend OS stage with Playwright Chromium.

The sandbox checks cover the runtime, container, host agent and guest filesystem.
The container supplies the shared Chrome inventory for the vulnerability and
update checks. Older branches use the inventory on their sandbox OS stage.
Critical image findings block the gate. The guest kernel and Firecracker pins
also block on high severity findings. The Go check fails on a reachable
vulnerability in the Linux amd64 build of the sandbox module.

Run the gate from the repository root. Use Docker with Buildx and access to
the hardened images, Go, an authenticated GitHub CLI and AWS credentials that
can read the update policy. A failed scan stops the gate.

```shell
git switch release/v4.7
ods audit gate && git tag v4.7.11 && git push origin v4.7.11
```

#### Tracking issues for blocking findings

`ods audit alert` keeps one open GitHub issue (label `cve-alert`) per package
and branch with a blocking finding. It reads the JSON results of earlier scans, applies the
allowlist, opens an issue for each newly blocking package, updates the issue
when the package gains an advisory, and closes the issues of packages that no
longer block. It prints the alerts that need announcing as JSON, including any
still labelled `cve-alert-pending` from a run that never announced them. The
[CVE Alerts workflow](../../.github/workflows/cve-alerts.yml) runs it daily and
after a failed deploy audit, opens a fix PR when a pin applies, and posts each
alert to Slack with the details in a thread.

CVE Alerts builds the sandbox images from the branch it scans. It runs the
browser vulnerability check without applying update deadlines. If a scan fails, CVE Alerts
still opens issues for new packages and marks the run as failed. It records
additional reports on existing issues. Only a complete scan can replace a
fix, retry pending work or close an issue. The runtime, container and root drive
reports together replace the old sandbox OS report. Each release branch uses
its own workflow and report list. The Go reachability check runs separately. A failure sends a
workflow alert and leaves the issue sync for the other scans running.

```shell
ods audit --web --python --ignore-url "" --format=json > deps.json
ods audit image docker.io/onyxdotapp/onyx-backend:edge --ignore-url "" --format=json > backend.json
ods audit alert --results deps.json --results backend.json --dry-run
```

Pass the results of every scan: a package missing from all of them counts as
resolved and has its issue closed. When a scan was skipped, pass `--keep-open`
to defer changes to existing fixes and prevent closures. `--scope <branch>` (default `main`) labels
the issues with the branch the results came from, so a package's issues on
`main` and on a release branch stay apart.

#### Managing the allowlist

Suppress a reviewed-and-accepted advisory so it stops blocking the gate:

```shell
# Interactive editor (add/edit/delete rows, then upload after a confirmation)
ods audit ignore

# Non-interactive add of a single suppression (a --reason is required)
ods audit ignore add GHSA-xxxx-xxxx-xxxx --ecosystem npm \
  --reason "not reachable in our usage" --expires 2026-09-01
```

`ods audit ignore add` stamps `added_by` from your git email, shows a diff, and
uploads the updated allowlist to S3 after a confirmation prompt (`--yes` skips
it). Suppress only advisories you've assessed — the allowlist gates every deploy.

The allowlist is a JSON document of the form:

```json
{
  "ignores": [
    {
      "id": "GHSA-xxxx-xxxx-xxxx",
      "ecosystem": "npm",
      "reason": "not reachable in our usage",
      "added_by": "you@onyx.app",
      "expires": "2026-09-01"
    }
  ]
}
```

`id` matches a finding's id or any of its aliases (case-insensitive); `ecosystem`
and `expires` are optional (an expired entry stops suppressing).

### `stamp` - Approve pull requests

Run `ods stamp <pr-number> [pr-number...]` to approve PRs in `onyx-dot-app/onyx` with your authenticated GitHub CLI account.
Use `-R onyx-internal` or `--repo onyx-internal` to approve PRs in `onyx-dot-app/onyx-internal`.
By default, ODS approves PRs authored by Onyx organization members or the Devin, Dependabot, and Mintlify bots.
Use `--allow-oss` to include external contributors for this invocation.
You can stamp an open draft PR by number. ODS applies the same author checks to drafts.
ODS skips approved, closed, and merged PRs. It also skips PRs you already approved at their current commit. If GitHub rejects an approval, ODS stops and reports the PR.

Use `--stack` or `-s` to approve a full PR stack from one PR number or GitHub stack number, for example `ods stamp -s 18880`.
For a GitHub stack number, ODS approves the PRs of that stack.
For a PR number, ODS finds the stack from the base branches:
ODS follows the base branches down. It stops at the default branch, or at a base branch that is not the head of an open PR, such as a release branch.
It then adds every open PR whose base is the branch of a PR in the stack, including fork PRs.
ODS stops with an error before any approval if two open PRs use the same branch below the given PR, or if more than 100 open PRs use one stack branch as their base.
It prints the stack and approves the PRs from the bottom up. The same author and approval checks apply to each PR.

### `run-ci` - Run CI on Fork PRs

Pull requests from forks don't automatically trigger GitHub Actions for security reasons.
This command creates a branch and PR in the main repository to run CI on a fork's code.

```shell
ods run-ci <pr-number>
```

**Example:**

```shell
# Run CI for PR #7353 from a fork
ods run-ci 7353

# Create a replacement PR for making edits and merging
ods run-ci 7353 --for-edits
```

`--for-edits` derives the editable branch from the contributor's branch. It
preserves `feat/`, `fix/`, `refactor/`, and `chore/` prefixes; otherwise it adds
`chore/`. For example, `fix/search-timeout` becomes
`fix/search-timeout-pr-7353-edits`. It also keeps the contributor's original PR
description and cherry-pick selection, and marks the new PR as superseding the
original. The replacement PR should be merged and the original PR closed
without merging. It cannot be combined with `--rerun`, which would discard
edits made on the replacement branch. The command also refuses to overwrite an
existing replacement PR or remote branch.

### `cherry-pick` - Backport Commits to Release Branches

Cherry-pick one or more commits to release branches and automatically create PRs.
Cherry-pick PRs created by this command are labeled `cherry-pick 🍒`.

```shell
ods cherry-pick <commit-sha> [<commit-sha>...] [--release <version>]
```

**Examples:**

```shell
# Cherry-pick a single commit (auto-detects release version)
ods cherry-pick abc123

# Cherry-pick to a specific release
ods cherry-pick abc123 --release 2.5

# Cherry-pick to multiple releases
ods cherry-pick abc123 --release 2.5 --release 2.6

# Cherry-pick multiple commits
ods cherry-pick abc123 def456 ghi789 --release 2.5
```

### `screenshot-diff` - Visual Regression Testing

Compare Playwright screenshots against baselines and generate visual diff reports.
Baselines are stored per-project and per-revision in S3:

```
s3://<bucket>/baselines/<project>/<rev>/
```

This allows storing baselines for `main`, release branches (`release/2.5`), and
version tags (`v2.0.0`) side-by-side. Revisions containing `/` are sanitised to
`-` in the S3 path (e.g. `release/2.5` → `release-2.5`).

```shell
ods screenshot-diff <subcommand>
```

**Subcommands:**

- `compare` - Compare screenshots against baselines and generate a diff report
- `upload-baselines` - Upload screenshots to S3 as new baselines

The `--project` flag provides sensible defaults so you don't need to specify every path.
When set, the following defaults are applied:

| Flag | Default |
|------|---------|
| `--baseline` | `s3://onyx-playwright-artifacts/baselines/<project>/<rev>/` |
| `--current` | `web/output/screenshots/` |
| `--output` | `web/output/screenshot-diff/<project>/index.html` |
| `--rev` | `main` |

The S3 bucket defaults to `onyx-playwright-artifacts` and can be overridden with the
`PLAYWRIGHT_S3_BUCKET` environment variable.

**`compare` Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--project` | | Project name (e.g. `admin`); sets sensible defaults |
| `--rev` | `main` | Revision baseline to compare against |
| `--from-rev` | | Source (older) revision for cross-revision comparison |
| `--to-rev` | | Target (newer) revision for cross-revision comparison |
| `--baseline` | | Baseline directory or S3 URL (`s3://...`) |
| `--current` | | Current screenshots directory or S3 URL (`s3://...`) |
| `--output` | `screenshot-diff/index.html` | Output path for the HTML report |
| `--threshold` | `0.2` | Per-channel pixel difference threshold (0.0–1.0) |
| `--max-diff-ratio` | `0.01` | Max diff pixel ratio before marking as changed |

**`upload-baselines` Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--project` | | Project name (e.g. `admin`); sets sensible defaults |
| `--rev` | `main` | Revision to store the baseline under |
| `--dir` | | Local directory containing screenshots to upload |
| `--dest` | | S3 destination URL (`s3://...`) |
| `--delete` | `false` | Delete S3 files not present locally |

**Examples:**

```shell
# Compare local screenshots against the main baseline (default)
ods screenshot-diff compare --project admin

# Compare against a release branch baseline
ods screenshot-diff compare --project admin --rev release/2.5

# Compare two revisions directly (both sides fetched from S3)
ods screenshot-diff compare --project admin --from-rev v1.0.0 --to-rev v2.0.0

# Compare with explicit paths
ods screenshot-diff compare \
  --baseline ./baselines \
  --current ./web/output/screenshots/ \
  --output ./report/index.html

# Upload baselines for main (default)
ods screenshot-diff upload-baselines --project admin

# Upload baselines for a release branch
ods screenshot-diff upload-baselines --project admin --rev release/2.5

# Upload baselines for a version tag
ods screenshot-diff upload-baselines --project admin --rev v2.0.0

# Upload with delete (remove old baselines not in current set)
ods screenshot-diff upload-baselines --project admin --delete
```

The `compare` subcommand writes a `summary.json` alongside the report with aggregate
counts (changed, added, removed, unchanged). The HTML report is only generated when
visual differences are detected.

### `trace` - View Playwright Traces from CI

Download Playwright trace artifacts from a GitHub Actions run and open them
with `playwright show-trace`. Traces are only generated for failing tests
(`retain-on-failure`).

```shell
ods trace [run-id-or-url]
```

The run can be specified as a numeric run ID, a full GitHub Actions URL, or
omitted to find the latest Playwright run for the current branch.

**Flags:**

| Flag | Default | Description |
|------|---------|-------------|
| `--branch`, `-b` | | Find latest run for this branch |
| `--pr` | | Find latest run for this PR number |
| `--project`, `-p` | | Filter to a specific project (`admin`, `exclusive`, `lite`) |
| `--list`, `-l` | `false` | List available traces without opening |
| `--no-open` | `false` | Download traces but don't open them |

When multiple traces are found, an interactive picker lets you select which
traces to open. Use arrow keys or `j`/`k` to navigate, `space` to toggle,
`a` to select all, `n` to deselect all, and `enter` to open. Falls back to a
plain-text prompt when no TTY is available.

Downloaded artifacts are cached in `/tmp/ods-traces/<run-id>/` so repeated
invocations for the same run are instant.

**Examples:**

```shell
# Latest run for the current branch
ods trace

# Specific run ID
ods trace 12345678

# Full GitHub Actions URL
ods trace https://github.com/onyx-dot-app/onyx/actions/runs/12345678

# Latest run for a PR
ods trace --pr 9500

# Latest run for a specific branch
ods trace --branch main

# Only download admin project traces
ods trace --project admin

# List traces without opening
ods trace --list
```

### `deploy edge` - Deploy main or a Branch to Edge

Build images from `origin/main` or a pushed branch, then deploy them to the
edge environment.

```shell
ods deploy edge [flags]
```

The command pushes the tag `dev-build-<branch>-<short-sha>` on the commit of
`--ref` (`dev-build-main-<short-sha>` for main). The tag starts
`deployment.yml`, which publishes the images to Docker Hub. When the build
succeeds, the command dispatches the configured deploy workflow with
`version_tag=<tag>`, or `version_tag=edge` for main.

The command never moves the `edge` tag. `deployment.yml` moves the `edge` git
tag and the `:edge` images to a build when its commit is the newest commit of
`main` that built. The "Edge Protection" tag ruleset blocks each other push of
the `edge` tag.

A `dev-build-` tag never moves. If the tag already points at the commit, the
command waits for its build and does not push again. If the tag points at
another commit, the command stops.

On first run, the command asks for the deploy target repo and the workflow
filename, and saves them in the ods config file.

| Flag                | Default | Description                                                         |
| ------------------- | ------- | ------------------------------------------------------------------- |
| `--ref`             | `main`  | Branch name or full commit SHA on origin to build                   |
| `--tag`             |         | Tag to push instead of the derived tag; must start `dev-build-`, and must not contain `cloud` or end in `-dev` |
| `--dry-run`         | `false` | Resolve the ref and tag only; push and dispatch nothing             |
| `--yes`             | `false` | Skip the confirmation prompt                                        |
| `--no-wait-deploy`  | `false` | Do not wait for the deploy workflow to finish                       |
| `--verify`          | `false` | Run pre-push hooks when you push the tag                            |
| `--target-repo`     |         | Deploy workflow repo (owner/name); overrides saved config           |
| `--target-workflow` |         | Deploy workflow filename; overrides saved config                    |

> [!IMPORTANT]
> For a branch deploy, the onyx repo's `release` environment must admit tags
> that match `dev-build-*` (Settings > Environments > release > Deployment
> branches and tags). Without this rule, GitHub rejects the build jobs. The
> images are public on Docker Hub. The scheduled nightly deploy replaces a
> branch deployment.

```shell
# Build and deploy origin/main
ods deploy edge

# Build and deploy a pushed branch
ods deploy edge --ref user/my-feature

# Show the tag, push nothing
ods deploy edge --ref user/my-feature --dry-run
```

### Testing Changes Locally (Dry Run)

Both `run-ci` and `cherry-pick` support `--dry-run` to test without making remote changes:

```shell
# See what would happen without pushing
ods run-ci 7353 --dry-run
ods cherry-pick abc123 --release 2.5 --dry-run
```

## Upgrading

To upgrade the stable version, upgrade it as you would any other [requirement](https://github.com/onyx-dot-app/onyx/tree/main/backend/requirements#readme).

## Building from source

Generally, `go build .` or `go install .` are sufficient.

`go build .` will output a `tools/ods/ods` binary which you can call normally,

```shell
./ods --version
```

while `go install .` will output to your [GOPATH](https://go.dev/wiki/SettingGOPATH) (defaults `~/go/bin/ods`),

```shell
~/go/bin/ods --version
```

_Typically, `GOPATH` is added to your shell's `PATH`, but this may be confused easily during development
with the pip version of `ods` installed in the Onyx venv._

To build the wheel,

```shell
uv build --wheel
```

To build and install the wheel,

```shell
uv pip install .
```

## Build constraints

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
moving it everywhere at once: the `go` directive in every `go.mod`, the `golang`
image tag and digest in `cli/Dockerfile` and `microvm/Dockerfile`, the `setup-go`
and `GO_VERSION` pins across `.github/workflows/`, `GO_VERSION` and both tarball
checksums in `.devcontainer/Dockerfile`, the `go-bin` pin in all three
`pyproject.toml` files and in `tools/requirements/build-constraints.in`, the
compiled `build-constraints.txt`, and the golangci-lint `language_version` in
`.pre-commit-config.yaml`. A new Go release can need a newer golangci-lint, so
run the hook on a file in each module after the bump.

## Deploy

Releases are deployed automatically when git tags prefaced with `ods/` are pushed to [GitHub](https://github.com/onyx-dot-app/onyx/tags).

`ods release ods` calculates and pushes the next tag for you,

```shell
ods release ods              # bumps the patch version
ods release ods --bump minor
ods release ods --version 0.14.0
ods release ods --dry-run    # computes the version, tags nothing
```

The workflow also opens a PR moving every `onyx-devtools==` pin in the repo to
the new version, so no follow-up commit is needed.

> [!IMPORTANT]
> `ods release` tags **`HEAD`**, not `main`, and does not check which branch you
> are on. Compare `git rev-parse HEAD` with `git rev-parse origin/main` first.
> Tagging from a stale branch publishes that branch under the new version.

See also, [`.github/workflows/release-devtools.yml`](https://github.com/onyx-dot-app/onyx/blob/main/.github/workflows/release-devtools.yml).
