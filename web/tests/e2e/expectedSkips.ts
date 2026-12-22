/**
 * Tests that may skip in CI, with the reason. SkipReporter fails the run when
 * any other test skips. A key is the spec path under tests/e2e, then the titles
 * joined with " › ". It must match exactly, so that a new skip in the same group fails.
 *
 * Remove the entry when you repair or delete the test.
 */
const DISABLED = "Disabled in the spec";
const PLAYGROUND = "Needs a playground deployment";
const NO_API_KEY = "CI has no API key for the provider";

export const EXPECTED_SKIPS: Record<string, string> = {
  "admin/ee_feature_redirect.spec.ts › EE Feature Redirect › redirects to /chat with toast when EE features are not licensed":
    "Runs only without a license",
  "admin/users/users.spec.ts › Users page: sorting › clicking Account Type sort twice reorders rows":
    "Needs two account types among the visible users",
  "admin/web-search/web_content_providers.spec.ts › Web Content Provider Configuration @exclusive › Firecrawl Provider › should configure Firecrawl as web crawler":
    NO_API_KEY,
  "admin/web-search/web_content_providers.spec.ts › Web Content Provider Configuration @exclusive › Firecrawl Provider › should switch back to Onyx Web Crawler from Firecrawl":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Brave Provider › should configure Brave as web search provider":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Exa Provider › should configure Exa as web search provider":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Google PSE Provider › should configure Google PSE as web search provider":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Google PSE Provider › should fail when changing search engine ID with stored API key":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Google PSE Provider › should reconnect with stored API key using update key button":
    NO_API_KEY,
  "admin/web-search/web_search_providers.spec.ts › Web Search Provider Configuration @exclusive › Provider Switching › should switch between configured providers":
    NO_API_KEY,
  "auth/password_managements.spec.ts › Admin resets own password and logs in with new password":
    DISABLED,
  "auth/password_managements.spec.ts › User changes password and logs in with new password":
    DISABLED,
  "chat/current_agent.spec.ts › Assistant Drag and Drop": DISABLED,
  "chat/dev_stack.spec.ts › dev stack streams and persists a backend chat response":
    "Needs the local scripted LLM server",
  "chat/scroll_behavior.spec.ts › Chat Scroll Behavior › Opening existing conversation positions correctly":
    DISABLED,
  "chat/welcome_page.spec.ts › Welcome page: /app (dark mode) › send button is visible in the input bar":
    DISABLED,
  "chat/welcome_page.spec.ts › Welcome page: /app (light mode) › send button is visible in the input bar":
    DISABLED,
  "connectors/federated_slack.spec.ts › Federated Slack Connector - Create, OAuth Modal, and User Settings Flow":
    DISABLED,
  "onboarding/playground_onboarding.spec.ts › Playground onboarding @playground › a new creator answers, uploads a file and reaches chat":
    PLAYGROUND,
  "onboarding/playground_onboarding.spec.ts › Playground onboarding @playground › the getting-started card follows what the creator does":
    PLAYGROUND,
  "onboarding/playground_onboarding.spec.ts › Playground onboarding @playground › the sign-in card sends a sign-in link":
    PLAYGROUND,
  "playground/read_only.spec.ts › Playground read-only week @playground › reads work, changes are refused, and active again restores them":
    PLAYGROUND,
  "playground/talk_to_sales.spec.ts › Playground Talk to sales @playground › a link with talk-to-sales opens the panel on any page":
    PLAYGROUND,
  "playground/talk_to_sales.spec.ts › Playground Talk to sales @playground › an admin sees the days left and asks sales by email":
    PLAYGROUND,
  "playground/talk_to_sales.spec.ts › Playground Talk to sales @playground › the booking page opens inside the panel":
    PLAYGROUND,
};
