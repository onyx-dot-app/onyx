# Backend Tests

## Test Types

There are four test categories, ordered by increasing scope:

### Unit Tests (`tests/unit/`)

No external services. Mock all I/O with `unittest.mock`. Use for complex, isolated
logic (e.g. citation processing, encryption).

```bash
pytest -xv backend/tests/unit
```

### External Dependency Unit Tests (`tests/external_dependency_unit/`)

Real Postgres, Redis, MinIO, and OpenSearch available. Real OpenAI key when set. Real
Docker daemon when a Docker-backend test opts into it. Onyx application
processes (API server, Celery workers) are **not** running. Tests import and
call functions directly and can mock selectively.

Conditional external dependencies such as OpenAI are gated by `skipif` at the
top of the test file so the suite stays runnable in environments that lack the
relevant env var or credential.

Use when you need a real database or real API calls but want control over setup.

```bash
uv run --env-file .vscode/.env pytest backend/tests/external_dependency_unit
```

### Integration Tests (`tests/integration/`)

Full Onyx deployment running. Do not mock Onyx code. Faking an external service
(for example the scripted LLM server behind the `mock_llm` fixture) is fine.
Prefer this over other test types when possible. Most integration tests exercise
the product through HTTP API manager helpers under `tests/integration/common_utils`.
For the mock LLM server, see `tests/integration/README.md`.

```bash
uv run --env-file .vscode/.env pytest backend/tests/integration
```

The migrations suite (`tests/integration/tests/migrations/`) checks the migrations as a whole. It
does not test the data changes of one migration.

Shared state rules:

- A reset (`reset_all`) waits until no Celery task runs, and deletes the tasks that are in the
  queues. A task from before the reset cannot write into the new database.
- The seed and wait helpers return only after their writes are searchable. A new helper that
  waits for a write to the document index must refresh the index before it returns
  (`DocumentIndexClient().refresh()`).
- The reset does not clear OpenSearch, and CI runs a failed test group again on the same stack.
  Make the content of each test unique for each run, for example with `uuid4()`.

### Playwright / E2E Tests (`web/tests/e2e/`)

Full stack including web server. Use for frontend-backend coordination.

```bash
cd web && bun run playwright <TEST_NAME>
```

FastAPI TestClient buffers streaming responses. Use a real HTTP connection to test
output before completion. Browser packet fixtures test rendering, not backend persistence.

Before removing duplicate tests, compare their inputs, failure cases, and assertions.
Check expected results, not only equality between two implementation paths.

## Shared Fixtures

Shared fixtures live in `backend/tests/conftest.py`. Test subdirectories can define
their own `conftest.py` for directory-scoped fixtures.

External dependency chat tests can use `make_test_user` and
`default_llm_provider` from `backend/tests/external_dependency_unit/conftest.py`.
The user fixture removes users and their owned chat,
agent, tool, and MCP rows after each test. Shared agents remain intact. Set
`Persona.user_id` when a test creates an agent that the fixture must remove.
The provider fixture creates a unique provider, restores the previous chat
default, and removes its provider. Use these fixtures instead of direct setup
helpers when the test commits database changes.

## Running Tests Repeatedly (`pytest-repeat`)

Use `pytest-repeat` to catch flaky tests by running them multiple times:

```bash
# Run a specific test 50 times
pytest --count=50 backend/tests/unit/path/to/test.py::test_name

# Stop on first failure with -x
pytest --count=50 -x backend/tests/unit/path/to/test.py::test_name

# Repeat an entire test file
pytest --count=10 backend/tests/unit/path/to/test_file.py
```

## Best Practices

### Leave nothing behind

A test may reset or wipe shared state before it runs. It must not leave its own
state behind for a later test to see: rows, changed global defaults, Redis keys,
OpenSearch indexes, running threads, or settings on a pooled database connection.
Undo each change in a `finally` or a yield-fixture teardown.

External dependency unit tests check one case of this automatically. After each
test, an autouse fixture (`no_leaked_db_session_settings`) fails the test if it
returned a pooled connection with a session-level Postgres setting on it, such as
a plain `SET lock_timeout`. To change session state, use `SET LOCAL`, reset the
setting, or run on the `isolated_engine` fixture.

### Use `enable_ee` fixture instead of inlining

Enables EE mode for a test, with proper teardown and cache clearing.

```python
# Whole file (in a test module, NOT in conftest.py)
pytestmark = pytest.mark.usefixtures("enable_ee")


# Whole directory — add an autouse wrapper to the directory's conftest.py
@pytest.fixture(autouse=True)
def _enable_ee_for_directory(enable_ee: None) -> None:
    """Wraps the shared enable_ee fixture with autouse for this directory."""


# Single test
def test_something(enable_ee: None) -> None: ...
```

**Note:** `pytestmark` in a `conftest.py` does NOT apply markers to tests in that
directory — it only affects tests defined in the conftest itself (which is none).
Use the autouse fixture wrapper pattern shown above instead.

Do NOT inline `global_version.set_ee()` — always use the fixture.

### Craft sandbox network enforcement

Run the deployed Kubernetes networking suite against a disposable cluster with an enforcing CNI.
Test both `sandboxPod.netAdminLockdown=true` and `false` through the deployment's Helm values.
Set these variables for the target deployment:

```bash
export SANDBOX_TEST_FRONTEND_URL=http://localhost:3000
export SANDBOX_TEST_KUBE_CONTEXT=your-test-context
export SANDBOX_TEST_IP_FAMILY=ipv4
export SANDBOX_TEST_NET_ADMIN_LOCKDOWN=false
uv run pytest backend/tests/integration/tests/craft/k8s/networking
```

Set the expected lockdown value to match each Helm configuration.
The suite checks the actual pod configuration, proxy requests, and blocked direct API, public internet, and DNS connections.
DNS and public connection checks first verify that the target responds from the proxy.
Use an IPv6 cluster and `SANDBOX_TEST_IP_FAMILY=ipv6` to check that family.
