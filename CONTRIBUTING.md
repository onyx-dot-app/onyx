# Contributing to Onyx

Hey there! We are so excited that you're interested in Onyx.

## Table of Contents

- [Contribution Opportunities](#contribution-opportunities)
- [Contribution Process](#contribution-process)
- [Development Setup](#development-setup)
  - [Prerequisites](#prerequisites)
  - [Backend: Python Requirements](#backend-python-requirements)
  - [Frontend: Node Dependencies](#frontend-node-dependencies)
  - [Formatting and Linting](#formatting-and-linting)
- [Running the Application](#running-the-application)
  - [VSCode Debugger (Recommended)](#vscode-debugger-recommended)
  - [Manually Running for Development](#manually-running-for-development)
  - [Running in Docker](#running-in-docker)
- [macOS-Specific Notes](#macos-specific-notes)
- [Engineering Best Practices](#engineering-best-practices)
- [Release Process](#release-process)
- [Getting Help](#getting-help)
- [Enterprise Edition Contributions](#enterprise-edition-contributions)

---

## Contribution Opportunities

The [GitHub Issues](https://github.com/onyx-dot-app/onyx/issues) page is a great place to look for and share contribution ideas.

If you have your own feature that you would like to build, please create an issue and community members can provide feedback and upvote if they feel a common need.

---

## Contribution Process

To contribute, please follow the
["fork and pull request"](https://docs.github.com/en/get-started/quickstart/contributing-to-projects) workflow.

### 1. Get the feature or enhancement approved

Create a GitHub issue and see if there are upvotes. If you feel the feature is sufficiently value-additive and you would like approval to contribute it to the repo, tag [Yuhong](https://github.com/yuhongsun96) to review.

If you do not get a response within a week, feel free to email yuhong@onyx.app and include the issue in the message.

Not all small features and enhancements will be accepted as there is a balance between feature richness and bloat. We strive to provide the best user experience possible so we have to be intentional about what we include in the app.

### 2. Get the design approved

The Onyx team will either provide a design doc and PRD for the feature or request one from you, the contributor. The scope and detail of the design will depend on the individual feature.

### 3. IP attribution for EE contributions

If you are contributing features to Onyx Enterprise Edition, you are required to sign the [IP Assignment Agreement](contributor_ip_assignment/EE_Contributor_IP_Assignment_Agreement.md).

### 4. Review and testing

Your features must pass all tests and all comments must be addressed prior to merging.

### Implicit agreements

If we approve an issue, we are promising you the following:

- Your work will receive timely attention and we will put aside other important items to ensure you are not blocked.
- You will receive necessary coaching on eng quality, system design, etc. to ensure the feature is completed well.
- The Onyx team will pull resources and bandwidth from design, PM, and engineering to ensure that you have all the resources to build the feature to the quality required for merging.

Because this is a large investment from our team, we ask that you:

- Thoroughly read all the requirements of the design docs, engineering best practices, and try to minimize overhead for the Onyx team.
- Complete the feature in a timely manner to reduce context switching and an ongoing resource pull from the Onyx team.

---

## Development Setup

Onyx being a fully functional app, relies on some external software, specifically:

- [Postgres](https://www.postgresql.org/) (Relational DB)
- [OpenSearch](https://opensearch.org/) (Vector DB/Search Engine)
- [Redis](https://redis.io/) (Cache)
- [MinIO](https://min.io/) (File Store)
- [Nginx](https://nginx.org/) (Not needed for development flows generally)

> **Note:**
> This guide provides instructions to build and run Onyx locally from source with Docker containers providing the above external software.
> We believe this combination is easier for development purposes. If you prefer to use pre-built container images, see [Running in Docker](#running-in-docker) below.

### Prerequisites

- **Python 3.13** — Other versions may require code or dependency changes; 3.14 is not yet supported (some dependencies, e.g. `onnxruntime` and CUDA `torch`, do not yet ship 3.14 wheels).
- **Docker** — Required for running external services (Postgres, OpenSearch, Redis, MinIO).
- **Bun** — We use [bun](https://bun.sh) as the JavaScript package manager. Install it from https://bun.sh/docs/installation.

### Backend: Python Requirements

Install the version of [uv](https://docs.astral.sh/uv/) specified by `tool.uv.required-version` in `pyproject.toml`. Create a [virtual environment](https://docs.astral.sh/uv/pip/environments/#using-a-virtual-environment).

```bash
uv venv .venv --python 3.13
source .venv/bin/activate
```

_For Windows, activate the virtual environment using Command Prompt:_

```bash
.venv\Scripts\activate
```

If using PowerShell, the command slightly differs:

```powershell
.venv\Scripts\Activate.ps1
```

Install the required Python dependencies:

```bash
uv sync
```

Install Playwright for Python (headless browser required by the Web Connector):

```bash
uv run playwright install
```

### Frontend: Node Dependencies

Navigate to `onyx/web` and run:

```bash
bun install
```

### Formatting and Linting

#### Backend

Set up the git hooks (`ruff` / `ruff format` and the others in `.pre-commit-config.yaml`).
[prek](https://github.com/j178/prek) runs them, and `uv sync` installs it:

```bash
uv run prek install
```

If you installed the hooks with `pre-commit` before, run `uv run prek install --force` once instead.
Without `--force`, prek keeps the old hooks as `*.legacy` and runs them too. They fail, because
`uv sync` removes `pre-commit`.

We also use `ty` for static type checking. Onyx is fully type-annotated, and we want to keep it that way! To run the ty checks manually:

```bash
uv run ty check
```

#### Frontend

We use `oxfmt` for formatting. The desired version will be installed via `bun install` from the `onyx/web` directory. To run the formatter:

```bash
bunx oxfmt .  # from onyx/web
```

Pre-commit will also run oxfmt automatically on files you've recently touched. If re-formatted, your commit will fail. Re-stage your changes and commit again.

We use `oxlint` for linting. The desired version will be installed via `bun install` from the `onyx/web` directory. To run the linter:

```bash
bunx oxlint  # from onyx/web
bunx oxlint --fix  # auto-fix what it can
```

Pre-commit will also run oxlint automatically. If it reports errors, fix them and commit again.

---

## Running the Application

### VSCode Debugger (Recommended)

We highly recommend using VSCode's debugger for development.

#### Initial Setup

1. Copy `.vscode/env_template.txt` to `.vscode/.env`
2. Fill in the necessary environment variables in `.vscode/.env`

#### Using the Debugger

Before starting, make sure the Docker Daemon is running.

1. Open the Debug view in VSCode (Cmd+Shift+D on macOS)
2. From the dropdown at the top, select "Clear and Restart External Volumes and Containers" and press the green play button
3. From the dropdown at the top, select "Run All Onyx Services" and press the green play button
4. Navigate to http://localhost:3000 in your browser to start using the app
5. Set breakpoints by clicking to the left of line numbers to help debug while the app is running
6. Use the debug toolbar to step through code, inspect variables, etc.

> **Note:** "Clear and Restart External Volumes and Containers" will reset your Postgres and OpenSearch (relational-db and index). Only run this if you are okay with wiping your data.

**Features:**

- Hot reload is enabled for the web server, API server, and celery workers
  (celery is wrapped in `backend/scripts/dev_celery_reload.py` so breakpoints
  survive reloads — debugpy follows the watchfiles fork via `subProcess: true`)
- Python debugging is configured with debugpy
- Environment variables are loaded from `.vscode/.env`
- Console output is organized in the integrated terminal with labeled tabs

### Manually Running for Development

#### Docker containers for external software

You will need Docker installed to run these containers.

Navigate to `onyx/deployment/docker_compose`, then start up Postgres/OpenSearch/Redis/the object store with:

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d index relational_db cache object-store
```

(index refers to OpenSearch, relational_db refers to Postgres, and cache refers to Redis)

#### Running Onyx locally

To start the frontend, navigate to `onyx/web` and run:

```bash
bun run dev
```

Next, start the model server which runs the local NLP models. Navigate to `onyx/backend` and run:

```bash
uvicorn model_server.main:app --reload --port 9000
```

_For Windows (for compatibility with both PowerShell and Command Prompt):_

```bash
powershell -Command "uvicorn model_server.main:app --reload --port 9000"
```

The first time running Onyx, you will need to run the DB migrations for Postgres. After the first time, this is no longer required unless the DB models change.

Navigate to `onyx/backend` and with the venv active, run:

```bash
alembic upgrade head
```

Next, start the task queue which orchestrates the background jobs. Still in `onyx/backend`, run:

```bash
python ./scripts/dev_run_background_jobs.py
```

To run the backend API server, navigate back to `onyx/backend` and run:

```bash
AUTH_TYPE=basic uvicorn onyx.main:app --reload --port 8080
```

_For Windows (for compatibility with both PowerShell and Command Prompt):_

```bash
powershell -Command "
    $env:AUTH_TYPE='basic'
    uvicorn onyx.main:app --reload --port 8080
"
```

> **Note:** If you need finer logging, add the additional environment variable `LOG_LEVEL=DEBUG` to the relevant services.

#### Wrapping up

You should now have 4 servers running:

- Web server
- Backend API
- Model server
- Background jobs

Now, visit http://localhost:3000 in your browser. You should see the Onyx onboarding wizard where you can connect your external LLM provider to Onyx.

You've successfully set up a local Onyx instance!

### Running on a Local Kubernetes Cluster

For Onyx Craft (Build) development, sandboxes are real Kubernetes pods — run `make craft-up` to bring up a local kind cluster in one shot. See [Craft local Kubernetes development](deployment/helm/dev/README.md) for the full workflow.

### Running in Docker

You can run the full Onyx application stack from pre-built images including all external software dependencies.

Navigate to `onyx/deployment/docker_compose` and run:

```bash
docker compose up -d
```

After Docker pulls and starts these containers, navigate to http://localhost:3000 to use Onyx.

If you want to make changes to Onyx and run those changes in Docker, you can also build a local version of the Onyx container images that incorporates your changes:

```bash
docker compose up -d --build
```

> **Note:** Local builds use the public Docker Hub base images, so they need no extra
> registry access. Our release builds override the base images with the Docker Hardened
> Image (`dhi.io`) equivalents, so the published `onyxdotapp/onyx-web-server` and
> `onyxdotapp/onyx-model-server` images differ from a local `--build` in their base layers.

> **Note:** `docker-compose.yml`, `docker-compose.prod.yml` and
> `docker-compose.prod-no-letsencrypt.yml` are generated from `docker-compose.template.yml`
> by `ods generate-compose` (enforced by the `docker-compose-sync` pre-commit hook) — edit
> the template, not the generated files. See `deployment/docker_compose/README.md`.

---

## macOS-Specific Notes

### Setting up Python

Ensure [Homebrew](https://brew.sh/) is already set up, then install Python 3.13:

```bash
brew install python@3.13
```

Add Python 3.13 to your path by adding the following line to `~/.zshrc`:

```
export PATH="$(brew --prefix)/opt/python@3.13/libexec/bin:$PATH"
```

> **Note:** You will need to open a new terminal for the path change above to take effect.

### Setting up Docker

On macOS, you will need to install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and ensure it is running before continuing with the docker commands.

### Formatting and Linting

macOS will likely require you to remove some quarantine attributes on some of the hooks for them to execute properly. After installing the hooks, run the following command:

```bash
sudo xattr -r -d com.apple.quarantine ~/.cache/prek
```

---

## Engineering Best Practices

The team follows the [Engineering Best Practices](contributing_guides/best_practices.md).
Read them before you open a PR.

---

## Release Process

Onyx loosely follows the SemVer versioning standard.
A set of Docker containers will be pushed automatically to DockerHub with every tag.
You can see the containers [here](https://hub.docker.com/search?q=onyx%2F).

---

## Getting Help

We have support channels and generally interesting discussions on our [Discord](https://discord.gg/4NA5SbzrWb).

See you there!

---

## Enterprise Edition Contributions

If you are contributing features to Onyx Enterprise Edition (code under any `ee/` directory), you are required to sign the [IP Assignment Agreement](contributor_ip_assignment/EE_Contributor_IP_Assignment_Agreement.md) ([PDF version](contributor_ip_assignment/EE_Contributor_IP_Assignment_Agreement.pdf)).
