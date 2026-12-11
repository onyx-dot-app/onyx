# Onyx agent guide

Lints, type checks and hooks enforce most rules. Their failure messages name the fix.
This file holds what a check cannot know.

## Environment

- Python runs from the `uv` virtualenv at `.venv`. Create it with `uv sync --frozen`.
- `backend/tests/utils/aws_secrets.py` resolves test secrets: environment, then the gitignored
  `.vscode/.env` (copy `.vscode/env_template.txt`), then AWS Secrets Manager. If a secret does not
  resolve, ask the user. Do not skip the test.
- Assume that all Onyx services run. Each service writes `backend/log/<service_name>_debug.log`.
- Use the web app at `http://localhost:3000`, and call the API through it
  (`http://localhost:3000/api/...`), not on port 8080. Log in as `admin_user@example.com` with
  `TestPassword123!`. If the user does not exist, register it. The first user becomes an admin.
- Postgres: `PGPASSWORD="${POSTGRES_PASSWORD:-password}" psql -h "${POSTGRES_HOST:-localhost}" -U postgres -c "<SQL>"`.
  Without `psql`, use `docker exec onyx-relational_db-1 psql -U postgres -c "<SQL>"`.
- If `.agents-local.md` exists, read it and follow it.
- Rebase on `origin/main` when the branch conflicts with it or is more than 3 days old. Use
  `git merge origin/main` on a shared branch. Run `git fetch origin +refs/heads/main:refs/remotes/origin/main` before checking
  the age or resolving conflicts with main. The configured Claude Code and Codex hooks check this.

## Checks

`uv run --frozen prek run --files <path> ...` runs the configured checks for those files.
The configured Claude Code and Codex hooks run these checks when a turn ends. Run the relevant
test suites separately.

## Renames and removals

- Delete the old name in code. Do not keep an alias or a re-export. A name that is stored or set
  outside the code (a database value, an environment variable, a public API route, a Celery task
  name) needs a migration or a customer-facing change. See **Docs** under Judgment.
- Run the full type checks and fix each error that they list. The `ty` hook checks only the
  changed files, so it does not see a caller in a file that you did not change.
  - Backend, tests included: `uv run --frozen ty check` from the repo root.
  - Web: `cd web && bun run types:check`. Mobile: `cd mobile && bun run typecheck`.
    `web/lib/shared`: `bun run typecheck` in that directory.
- Search one time for the old strings that the type checks cannot see: tool names, JSON keys,
  routes, i18n keys, environment variables, `patch()` targets, fixtures and docs. Include each
  case form: `rg -n --hidden 'old_name|oldName|OldName|OLD_NAME|old-name'`.
- Use `ast-grep` for mechanical rewrites. If it is not installed, run it as
  `uvx --from ast-grep-cli ast-grep`. It changes code, not strings or comments. The commands
  below show the diff. Add `-U` to write it, then run `prek` on the changed files to format them.
  - Python, a name that no other symbol, attribute or parameter uses:
    `ast-grep run -l python -p old_name -r new_name backend`.
  - TSX, one prop of one component:

    ```sh
    ast-grep scan --inline-rules '
    id: rename-prop
    language: tsx
    rule:
      kind: property_identifier
      regex: ^icon$
      inside:
        kind: jsx_attribute
        inside: { has: { field: name, regex: ^InputTypeIn$ } }
    fix: leftIcon' web/src
    ```

  - A pattern such as `f($$$A, old=$V, $$$B)` leaves a stray comma when `$$$A` is empty. Match
    only the name node with a rule, as in the TSX example. A TypeScript name pattern does not match
    type references. The type checks find those.
- Last, run the tests that the change reaches, one time.
- When the old import can still resolve (a module that stays, or a package that is still
  installed), add it to a ban list with the replacement in its message:
  `[tool.ruff.lint.flake8-tidy-imports.banned-api]` in `pyproject.toml` (application code only,
  not tests), or `no-restricted-imports` in `web/.oxlintrc.json` (also in each override that
  sets the rule again) or `mobile/eslint.config.js`.

## Sub-project guides

Read the guide for the area you change: `backend/AGENTS.md`, `web/AGENTS.md` (also `desktop/`),
`mobile/AGENTS.md` and `documentation/AGENTS.md`. Mobile does not follow the web rules.

## Judgment

- **Docs.** When a change alters what a customer sees or configures (UI, admin settings,
  connectors, environment variables, the public API, deployment), update the matching page in
  `documentation/` in the same PR. Follow `.agents/skills/docs-writing/SKILL.md`. Skip internal
  refactors, tests, CI and multi-tenant cloud operations.
- **Feature map.** `.agents/feature-map/` maps each product surface to its code. Before you change
  a surface or review a diff, start at `.agents/feature-map/INDEX.md`. If your change makes a map
  document wrong, fix it in the same PR.
- **Reuse.** Before you add a helper, pattern or convention, search for one that does the job and
  use it. If it does not do enough, extend it.
- **Tests.** Prefer integration tests. A regression test must fail without the fix: revert the
  fix, see the test fail, restore it. Run each test and README command that you add or change.
- **Flaky tests.** Fix the root cause. Do not add sleeps, skips or retries. After three failed
  rounds, ask a human.
- **Plans.** A plan in `plans/` names the issues to address, important notes, the implementation
  strategy and the tests. No code, timeline or rollback plan.
- **Review follow-up.** Name the defect class of each finding and fix every instance in one
  push. Read your fix diff before you push.
- **Writing.** Use ASD-STE100 Simplified Technical English: approved words, one word for one
  idea, short sentences, active voice.
- **Comments.** Write a comment only for a reason the code cannot show.
- More team practices: `contributing_guides/best_practices.md`.
