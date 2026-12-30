# Personal index scale harness

Measures how the personal index behaves with many users and templates: connect throughput,
indexing fan-out, the metadata sync, the search-time re-check and the Celery queues. CI does
not run it.

## What runs

| Part | Real or mock |
| --- | --- |
| Sign-in | Real Onyx OAuth routes. The harness plays the browser at the mock's consent screen |
| Google Drive | Mock Drive server (`tests/integration/mock_services/mock_google_drive_server`) |
| API server, Celery workers, beat | Real. The mock's `sitecustomize` sends their Google calls to the mock |
| Postgres, Redis, OpenSearch, file store | Real |
| Search | `POST /search/send-search-message`, no LLM |

The corpus has one Drive account per user with `--files-per-user` own files. The mock shares
30 % of the files with another account, a group or the whole domain. Template i lists a
different part of the account (My Drive and shared files, My Drive only, shared files only).

## Levels

| Level | Users | Templates | Pairs |
| --- | --- | --- | --- |
| L1 | 10 | 2 | 20 |
| L2 | 100 | 3 | 300 |
| L3 | 1,000 | 1 | 1,000 |
| L4 | 1,000 | 3 | 3,000 |
| L5 | 5,000 | 2 | 10,000 |

## Run it on an isolated stack

`--launch-local` resets the stack's Postgres, Redis and file store, seeds the dev license
from `ONYX_DEV_LICENSE`, and starts the mock, the API server, every Celery worker and beat. It
refuses the ports of the shared dev stack. Stop the API server and workers that `ods`
started for the stack first, or start the stack with `--profile minimal`.

```bash
ods --isolated stack up --profile minimal
cd backend
POSTGRES_PORT=<port> REDIS_PORT=<port> OPENSEARCH_REST_API_PORT=<port> \
S3_ENDPOINT_URL=http://localhost:<port> RUN_EE_TESTS=true \
uv run --env-file ../.vscode/.env python -m tests.manual.personal_index_scale.run \
    --level L1 --launch-local
```

The report is `personal_index_scale_reports/<level>-<time>/report.md` (and `report.json`).
Each process log is in the same folder.

## Run it on a deployment

Deploy the mock Drive server (it has a Dockerfile), and start the API server and every
worker with `PYTHONPATH=<mock server folder>` and `MOCK_GDRIVE_URL=<mock URL>`. Give the
harness the API server's own URL (a port-forward to its port 8080, not the `/api` path of the
web server), the mock URL, and the deployment's Postgres and Redis (also port-forwards). The
deployment must be new: the harness registers the first user as the admin. Without
`--api-log`, read the re-check figures from the `Personal index re-check` log lines.

```bash
uv run python -m tests.manual.personal_index_scale.run --level L3 \
    --api-url http://localhost:8080 --mock-url http://localhost:9650 \
    --mock-internal-url http://<mock service>:9650 --connect-concurrency 32
```

| Option | Use |
| --- | --- |
| `--users`, `--templates` | Change the level |
| `--mock-internal-url` | The mock URL that the API server and workers reach, when the harness reaches it through a port-forward |
| `--latencies-ms` | Mock latencies of the re-check matrix (default `50,200,800`) |
| `--search-rates`, `--search-seconds` | Searches per second, and how long each phase runs |
| `--hits` | Result set sizes (default `10,50`) |
| `--index-timeout-s` | How long to wait for every pair to index |
