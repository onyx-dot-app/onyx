# Connector-filter extraction eval (CI regression gate)

Scored regression eval for the source-scope filter extraction
(`decide_search_scope` in `onyx/secondary_llm_flows/source_filter.py`, driven by
`SOURCE_SCOPE_DECISION_PROMPT` in `onyx/prompts/filter_extration.py`).

`test_filter_extraction_regression.py` runs every eval question in
`scope_eval_cases.py` directly through `decide_search_scope` (real LLM, no
agent loop). A single failing case fails the test, and the report lists every
failure with expected vs got. Each case gets one retry to absorb LLM wobble,
and a scope covering every connected source grades the same as unscoped.

The CI job is **non-blocking** (`continue-on-error`). A red eval is a signal
to read, not a merge gate, because the backoff advance-vs-re-search cases can
flake with cheap models.

The dataset covers the behaviors the prompt is responsible for:

- **unscoped** — a topic, product name, or unconnected source must never be
  invented into a filter.
- **false-positive**: a connected source named as the question's topic, not
  as where to look, stays unscoped.
- **combined** — "search A and B" holds the full named set, every cycle.
- **backoff** — "check A first, then B" advances one source per cycle,
  re-searches on a topic shift, and broadens once exhausted.
- **multi-turn** — directives persist across same-topic follow-ups, are
  overridden by newer directives, and don't leak into new topics.

## When it runs

CI runs this via `.github/workflows/pr-connector-filter-eval.yml`, which
triggers ONLY when `onyx/prompts/filter_extration.py`,
`onyx/secondary_llm_flows/source_filter.py`, or this suite changes — a prompt
tweak gets scored against the full dataset before it merges, and no other PR
pays for the LLM calls. The suite lives under `tests/evals` (not
`tests/external_dependency_unit`) so the External Dependency Unit Tests CI
matrix doesn't discover and spin up a job for it on every backend PR; it
still reuses that tree's fixtures via explicit imports in `conftest.py`.
Everywhere else the suite is skipped unless `RUN_CONNECTOR_FILTER_EVAL=1`
is set.

## Run locally

```bash
RUN_CONNECTOR_FILTER_EVAL=1 \
    EVAL_LLM_PROVIDER="<provider display name>" EVAL_LLM_MODEL="claude-haiku-4-5" \
    python -m dotenv -f .vscode/.env run -- \
    pytest -sv backend/tests/evals/connector_filter_eval
```

Requires Postgres/Redis up. `EVAL_LLM_PROVIDER` is the provider's *configured
name* in Onyx (e.g. `"DevEnvPresetOpenAI"`), not the slug `"openai"`; when the
env vars are unset the tenant default provider is used. In CI (fresh database,
no provider configured) the conftest auto-provisions an OpenAI provider from
`OPENAI_API_KEY` using `CI_OPENAI_MODEL`. Real calls take their model from
`backend/tests/common/models.py`: `CI_OPENAI_MODEL` or `CI_ANTHROPIC_MODEL`.

The test prints a per-case report (expected vs got, per-category breakdown) —
run with `-s` to see it on success too.

## Extending / tuning

- Add cases to `scope_eval_cases.py` (name, category, user turns, connected
  sources, cycle state, expected scope). Expectations are graded on the
  resolved scope set only, never answer phrasing.
- `CONNECTOR_FILTER_EVAL_ATTEMPTS` sets attempts per case (default 2; a case
  passes if any attempt matches).
