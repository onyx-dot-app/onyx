/**
 * Tests that may skip in CI, with the reason. SkipReporter fails the run when
 * any other test skips. A key is the spec path under tests/e2e, then the titles
 * joined with " › ". It matches every test that starts with it.
 *
 * Remove the entry when you repair or delete the test.
 */
const DISABLED = "Disabled in the spec";
const PLAYGROUND = "Needs a playground deployment";
const NO_API_KEY = "CI has no API key for the provider";

export const EXPECTED_SKIPS: Record<string, string> = {
  "admin/ee_feature_redirect.spec.ts": "Runs only without a license",
  "admin/users/users.spec.ts › Users page: sorting › clicking Account Type sort twice reorders rows":
    "Needs two account types among the visible users",
  "admin/web-search/web_content_providers.spec.ts › Web Content Provider Configuration @exclusive › Firecrawl Provider":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive":
    NO_API_KEY,
  "auth/password_managements.spec.ts": DISABLED,
  "auth/pat_management.spec.ts": "Skips in the admin project, the only one",
  "chat/current_agent.spec.ts › Assistant Drag and Drop": DISABLED,
  "chat/dev_stack.spec.ts": "Needs the local scripted LLM server",
  "chat/scroll_behavior.spec.ts › Chat Scroll Behavior › Opening existing conversation positions correctly":
    DISABLED,
  "chat/welcome_page.spec.ts › Welcome page: /app (light mode) › send button is visible in the input bar":
    DISABLED,
  "chat/welcome_page.spec.ts › Welcome page: /app (dark mode) › send button is visible in the input bar":
    DISABLED,
  "connectors/federated_slack.spec.ts": DISABLED,
  "onboarding/playground_onboarding.spec.ts": PLAYGROUND,
  "playground/read_only.spec.ts": PLAYGROUND,
  "playground/talk_to_sales.spec.ts": PLAYGROUND,
};
