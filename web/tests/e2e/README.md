# Playwright E2E Test Rules

Hard rules for tests under `web/tests/e2e/`. Read before adding or modifying a spec.

For the broader Onyx testing strategy and where Playwright fits among unit / external-dependency / integration tests, see `backend/AGENTS.md` ("Tests") and `backend/tests/README.md`. For Jest + React Testing Library guidance for component tests, see `web/tests/README.md`.

## 1. Use the Page Object Model

All locators and interactions for a UI surface live on a Page Object class — never inline in a spec.

- One class per surface (e.g. `ChatPage`, `InputBar`, `AdminUsersPage`).
- Page objects live in `tests/e2e/pages/` — one file per class, named after the surface. Keep spec-only helpers (flow glue, assertion utilities) out of `pages/`; those stay beside their specs or in `tests/e2e/utils/`.
- Composite pages expose nested objects: `chatPage.inputBar.someMethod()`.
- Specs call methods on the page object. They do not construct locators.
- When extending coverage for an area that has no page object, create one before writing the spec.

```typescript
// ✅ Good — spec calls into the POM
await chatPage.goto();
await chatPage.inputBar.type("hello");
await chatPage.inputBar.send();
await chatPage.expectHumanMessage("hello");

// ❌ Bad — raw locators in the spec
await page.goto("/app");
await page.locator('[contenteditable="true"]').fill("hello");
await page.keyboard.press("Enter");
await expect(page.locator(".message")).toContainText("hello");
```

**Why:** specs that read like a description of user behavior are easier to scan, review, and refactor. Locator churn changes one POM method, not every spec that touched the surface.

**Locator priority** — when defining locators on a page object, prefer in this order:

1. `data-testid` / `aria-label` (`getByTestId`, `getByLabel`) — preferred for Onyx components.
2. Role-based (`getByRole`) — standard HTML elements.
3. Text / label (`getByText`, `getByLabel`) — visible text content.
4. CSS selectors (`locator(...)`) — last resort, only when nothing above works.

Never reach for complex CSS/XPath when a built-in locator fits.

## 2. Use auto-retrying matchers — never `getAttribute` / `evaluate` for async state

Playwright's `expect(locator).*` matchers retry until the assertion passes or the timeout expires. `locator.getAttribute()` and `page.evaluate()` are single snapshots — they read the DOM exactly once and fail immediately on a stale read.

If the value can be set by a React state update, an effect, a microtask, or anything else asynchronous, snapshot reads will flake.

| Asserting on | Use                                                              | Don't use                                         |
| ------------ | ---------------------------------------------------------------- | ------------------------------------------------- |
| Attribute    | `expect(locator).toHaveAttribute(name, value)`                   | `locator.getAttribute(name)` then `expect(...)`   |
| Class        | `expect(locator).toHaveClass(/regex/)` / `.not.toHaveClass(...)` | `page.evaluate(el => el.classList.contains(...))` |
| Text         | `expect(locator).toHaveText(value)` / `toContainText(value)`     | `locator.textContent()` then `expect(...)`        |
| Count        | `expect(locator).toHaveCount(n)`                                 | `locator.count()` then `expect(...)`              |
| Visibility   | `expect(locator).toBeVisible()` / `toBeHidden()`                 | manual `isVisible()` checks                       |
| Value        | `expect(locator).toHaveValue(value)`                             | `locator.inputValue()` then `expect(...)`         |

```typescript
// ✅ Good — retries until the attribute settles
await expect(tile).toHaveAttribute("data-text", "modified text");

// ❌ Bad — one-shot read, flakes when the attribute updates after a React render
const text = await tile.getAttribute("data-text");
expect(text).toBe("modified text");

// ✅ Good — retries until the class settles
await expect(tile.first()).toHaveClass(/rich-input-tile-selected/);

// ❌ Bad — one-shot DOM snapshot
const selected = await page.evaluate(
  () => !!document.querySelector(".rich-input-tile-selected")
);
expect(selected).toBe(true);
```

`getAttribute` / `evaluate` / `textContent` / `count` are still appropriate when you need the value for control flow inside the spec (e.g. branching on it, logging it). They are not appropriate as the basis of an assertion on async state.

## 3. The LLM is the scripted mock LLM server

Every LLM call of the Playwright deployment goes to the scripted mock LLM server
(`backend/tests/integration/mock_services/mock_llm_server/server.py`). Global setup registers its `default` script and
makes the public `openai_compatible` provider "PW Mock LLM" the default. The script's default reply answers every
request that no conversation serves with `This is a mock LLM response.`

To script a turn, use `tests/e2e/utils/mockLlm.ts`. Add a conversation to the default script that matches a nonce,
and put the nonce in the chat message. Do not change the default provider to script a spec: all workers share it.

```typescript
const nonce = mockLlmNonce();
await addMockLlmConversation({
  name: nonce,
  conditions: { prompt_contains: [nonce] },
  replies: [
    { tool_calls: [{ id: `call-${nonce}`, name: "tool_0", arguments: {} }] },
    { text: "Done.", conditions: { has_results_for: [`call-${nonce}`] } },
  ],
});
await sendMessage(page, `Run tool_0. ${nonce}`);
```

A tool-free request (no tools and no tool results), such as session naming, gets the default reply unless a
conversation or reply `conditions` set `has_tools: false`. The web app names a new chat after the first answer without
waiting for it, so its naming request can overlap the next turn. Set `has_tools: false` only on a reply that must
answer a tool-free chat turn.

To run the specs locally, start the server with the rest of the stack:

```bash
cd deployment/docker_compose
docker compose -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.mock-llm-test.yml up -d
```

The integration catalog spec also needs the mock MCP vendor. Run it in one of two ways:

- In Compose: add `-f docker-compose.mock-mcp-vendor-test.yml -f docker-compose.mock-vendor-catalog-test.yml` and
  `--wait`, and set `MOCK_MCP_VENDOR_URL=http://host.docker.internal:8096` when you run the spec.
- On the host: add only `-f docker-compose.mock-vendor-catalog-test.yml`, and leave `MOCK_MCP_VENDOR_URL` unset. The
  spec starts the vendor on the host at port 8096 on all addresses, so do not set `MCP_TEST_SERVER_BIND_HOST` to a
  loopback address.

In both ways, the browser opens the vendor's sign-in at `host.docker.internal`. If that name does not resolve on your
machine (as on Linux), add `127.0.0.1 host.docker.internal` to `/etc/hosts`, as CI does.

You can also run it on the host with
`cd backend && MOCK_LLM_SERVER_PORT=8095 python -m tests.integration.mock_services.mock_llm_server.server`.
The runner reaches the server at `MOCK_LLM_SERVER_URL` (default `http://localhost:8095`), and the backend reaches it
at `MOCK_LLM_BACKEND_URL` (default `http://mock_llm_server:8095`). When the backend runs on the host, set
`MOCK_LLM_BACKEND_URL=http://localhost:8095`. Global setup replaces the default LLM of the target deployment.

For interruption tests, set `pause_after_first_chunk` on a scripted reply to a
unique gate ID. Wait for the first text in the browser, perform the interruption,
then call `releaseMockLlmGate(gateId)`. Release the gate in `finally` too. This
holds the provider response without mocking the chat API or using fixed sleeps.
Set `heartbeat_while_paused: true` to keep emitting whitespace while the answer
is held. This tests cancellation during streaming; leave it off to test a blocked read.

To fail a turn after some streamed text, set `error_after_text` on a scripted reply.
The stream sends the reply text, then ends with that provider error.

`chat/stream_recovery.spec.ts` covers real chat streaming, saved history, reloads,
network loss, and stopping. Keep packet fixtures in rendering tests: they test
presentation, but do not verify the SDK, stream buffer, or saved history.
Screenshot helpers only compare baselines when `VISUAL_REGRESSION=true`; their
default mode captures images without checking them.

`incognito_history.spec.ts` checks private context between turns and explicit exit.
Incognito currently ends its ephemeral context on `pagehide`, including reloads,
and its history endpoint reads redacted database rows;
live reload recovery is not a supported contract for usage-only incognito chats.

## 4. Code mode

CI runs the specs tagged `@code-mode` a second time, in the `code-mode` project, against a backend with
`CODE_MODE_ENABLED=true`. The model then calls most tools from `execute_code` programs, so a scripted native tool call
does not match. Tag a spec when its backend flow or rendering differs in code mode. Script tool calls with
`mockLlmToolCallReply`, which picks the call shape for the mode, or branch on `CODE_MODE_ENABLED`. Both are in
`tests/e2e/utils/mockLlm.ts` and read the variable that CI also sets for the runner. Set it the same way locally.

## Flaky tests

Do not add sleeps, skips, or retries to make a flaky test pass. Find and fix
the root cause. If you delete the test, write down why and tell the user.
After three failed fix rounds, stop and ask a human for help.

oxlint enforces this. It rejects `waitForTimeout`, frame waits, `networkidle`, raised
timeouts and retries, and skips without a reason. Wait with a locator assertion, a specific
response, or `expect.poll`. Give a conditional `test.skip` a reason as its second argument. Put
`// Skip: <reason> <issue URL>` directly above a disabled test.

In CI, a skip that is not in `tests/e2e/expectedSkips.ts` fails the run. A skip usually means
that the setup is broken, for example the license is missing. Repair the setup first. Add an
entry only when the test cannot run in CI.

Start a response or request wait before the action that sends the request. A wait that
starts after the action can miss a fast response. oxlint rejects an awaited
`waitForResponse` or `waitForRequest`.

```typescript
const saved = page.waitForResponse("**/api/admin/settings");
await saveButton.click();
expect((await saved).ok()).toBe(true);
```

## Shared fixtures and shared state

Import `test` from `@tests/e2e/fixtures/base`, not from `@playwright/test`. oxlint enforces
this. When a test ends, the base `test` removes the routes of the test's own context and its
pages, so a route callback that is still running cannot fail the test. A context or page that
a spec opens with `browser.newContext()` or `browser.newPage()` does not get this cleanup.
Remove its routes before you close it.

The `admin` project runs specs in parallel. A test that changes workspace-wide state (workspace
settings, the default group, the default agent, the default LLM or web search provider) or the
state of a user that other specs share (such as the admin user) puts `@exclusive` in its title.
The `exclusive` project runs these tests one at a time.
