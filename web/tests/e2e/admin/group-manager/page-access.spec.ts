/**
 * Which admin pages a scoped group manager reaches, and that each one renders.
 *
 * The sidebar is driven by `admin_capabilities` (effective permissions ∪ the scoped
 * bundle) while every route enforces its own gate, so the two can disagree in both
 * directions: a page offered but 403ing, or a page reachable but never linked. The
 * discovered set is asserted exactly — an extra entry is over-exposure, a missing one
 * is a manager locked out of their own work.
 */

import { worldTest as test, expect, actAsManager } from "./fixtures";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

/**
 * Heading each page renders once its own content has loaded — the app has no <main>
 * landmark, and a heading proves the page body arrived rather than just the shell.
 */
const PAGE_HEADINGS: Record<string, string> = {
  [ADMIN_ROUTES.AGENTS.path]: "Agents",
  [ADMIN_ROUTES.INTEGRATIONS.path]: "Integrations",
  [ADMIN_ROUTES.INDEXING_STATUS.path]: "Indexing Status",
  [ADMIN_ROUTES.CONNECTORS.path]: "Connectors",
  [ADMIN_ROUTES.DOCUMENT_SETS.path]: "Document Sets",
};

/** Unlocked by the scoped bundle alone, with no feature flag or tier behind them. */
const ALWAYS_PAGES = [ADMIN_ROUTES.INTEGRATIONS.path, ADMIN_ROUTES.AGENTS.path];

/** Also require `vectorDbEnabled`. */
const VECTOR_DB_PAGES = [
  ADMIN_ROUTES.CONNECTORS.path,
  ADMIN_ROUTES.DOCUMENT_SETS.path,
  ADMIN_ROUTES.INDEXING_STATUS.path,
];

/** Also requires Tier.ENTERPRISE, which the run's license decides. */
const TIER_GATED_PAGES = [ADMIN_ROUTES.GROUPS.path];

/** Nothing outside this may ever appear — anything else is over-exposure. */
const ALLOWED_PAGES: string[] = [
  ...ALWAYS_PAGES,
  ...VECTOR_DB_PAGES,
  ...TIER_GATED_PAGES,
];

/**
 * The admin chrome reads these on every page and shows nothing from them to a
 * user who cannot read them, so a refusal is not a page failure.
 */
const CHROME_REQUESTS = [
  "/api/license",
  "/api/admin/billing/billing-information",
];

/** Admin-only pages that must not be linked, and must refuse a direct visit. */
const FORBIDDEN_PAGES = [
  ADMIN_ROUTES.AI_PROVIDERS.path,
  ADMIN_ROUTES.LLM_MODELS.path,
  ADMIN_ROUTES.USERS.path,
  ADMIN_ROUTES.WEB_SEARCH.path,
];

// seeding a whole scoped world plus several re-logins puts these well past the
// default budget; the work is real, not a hang
test.describe.configure({ timeout: 240_000 });

test.describe("scoped manager admin surface", () => {
  test("sidebar exposes exactly the scoped-manager pages", async ({
    page,
    world,
  }) => {
    const managerClient = await actAsManager(page, world.manager);
    await page.goto(ADMIN_ROUTES.INDEXING_STATUS.path);
    await page.waitForLoadState("networkidle");

    const hrefs = await page.evaluate(() => {
      const sidebar = document.querySelector(".opal-sidebar-root__column");
      if (!sidebar) return [];
      const found = new Set<string>();
      sidebar
        .querySelectorAll<HTMLAnchorElement>('a[href^="/admin/"]')
        .forEach((a) => found.add(a.getAttribute("href")!));
      return Array.from(found);
    });

    // over-exposure is the security half: nothing outside the bundle may appear
    expect(hrefs.sort()).toEqual(
      hrefs.filter((h) => ALLOWED_PAGES.includes(h)).sort()
    );
    // under-exposure: the unconditional pages must always be linked
    for (const path of ALWAYS_PAGES) {
      expect(hrefs, `${path} missing from the sidebar`).toContain(path);
    }
    // the rest only when their feature flag is on
    if (await managerClient.isVectorDbEnabled()) {
      for (const path of VECTOR_DB_PAGES) {
        expect(hrefs, `${path} missing with vector db enabled`).toContain(path);
      }
    }
  });

  test("every offered page renders for the manager", async ({
    page,
    world,
  }) => {
    const managerClient = await actAsManager(page, world.manager);
    const reachable = (await managerClient.isVectorDbEnabled())
      ? [...ALWAYS_PAGES, ...VECTOR_DB_PAGES]
      : ALWAYS_PAGES;
    // Each entry names the page that sent the request, from its referer, so a
    // late reply to one page is not blamed on the next.
    const refused: string[] = [];
    page.on("response", (response) => {
      const { pathname } = new URL(response.url());
      if (
        response.status() === 403 &&
        pathname.startsWith("/api/") &&
        !CHROME_REQUESTS.includes(pathname)
      ) {
        const referer = response.request().headers()["referer"];
        const from = referer ? new URL(referer).pathname : "unknown page";
        refused.push(`${from} -> ${pathname}`);
      }
    });

    for (const path of reachable) {
      await page.goto(path);
      await expect(page).toHaveURL(new RegExp(`${path}(\\?.*)?$`));
      await expect(page.getByLabel("admin-page-title")).toContainText(
        PAGE_HEADINGS[path]!,
        { timeout: 30000 }
      );
      await expect(page.getByText("Loading …")).toHaveCount(0);
    }
    expect(refused, "requests that the API refused").toEqual([]);
  });

  test("admin-only pages stay out of reach", async ({ page, world }) => {
    await actAsManager(page, world.manager);

    for (const path of FORBIDDEN_PAGES) {
      await page.goto(path);
      await expect(page).not.toHaveURL(new RegExp(`${path}$`));
    }
  });
});
