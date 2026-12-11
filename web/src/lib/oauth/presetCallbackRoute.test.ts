import { existsSync, readdirSync } from "node:fs";
import path from "node:path";
import { getPathMatch } from "next/dist/shared/lib/router/utils/path-match";

// The redirect URI of preset sign-ins (backend presets.py). OAuth apps are
// registered with it, so it stays; a rewrite serves it from another page.
const PRESET_CALLBACK = "/craft/v1/apps/oauth/callback";
const APP_DIR = path.join(__dirname, "../../app");

interface Route {
  source: string;
  destination: string;
  permanent?: boolean;
}

/** Whether a page serves `route`, also from a route group such as
 * `(list)`, which Next.js leaves out of the URL. */
function hasPage(route: string, dir: string = APP_DIR): boolean {
  const [segment, ...rest] = route.split("/").filter(Boolean);
  if (segment === undefined && existsSync(path.join(dir, "page.tsx")))
    return true;
  if (segment !== undefined && existsSync(path.join(dir, segment)))
    if (hasPage(rest.join("/"), path.join(dir, segment))) return true;
  return readdirSync(dir, { withFileTypes: true }).some(
    (entry) =>
      entry.isDirectory() &&
      /^\(.+\)$/.test(entry.name) &&
      hasPage(route, path.join(dir, entry.name))
  );
}

async function loadConfig(): Promise<{
  rewrites: () => Promise<Route[]>;
  redirects: () => Promise<Route[]>;
}> {
  const load = require("../../../next.config.js");
  return load("phase-production-build", { defaultConfig: {} });
}

/** The first redirect that matches `pathname`, as Next.js picks it. */
function firstRedirect(redirects: Route[], pathname: string): Route | null {
  return (
    redirects.find((redirect) => getPathMatch(redirect.source)(pathname)) ??
    null
  );
}

test("the preset OAuth callback renders outside /craft", async () => {
  const config = await loadConfig();
  const rewrites = await config.rewrites();
  const target =
    rewrites.find((rewrite) => rewrite.source === PRESET_CALLBACK)
      ?.destination ?? PRESET_CALLBACK;

  expect(hasPage(PRESET_CALLBACK)).toBe(false);
  expect(target.startsWith("/craft")).toBe(false);
  expect(hasPage(target)).toBe(true);
  expect(firstRedirect(await config.redirects(), PRESET_CALLBACK)).toBeNull();
});

test.each([
  ["/craft", "/app"],
  ["/craft/v1", "/app"],
  ["/craft/v1/apps", "/app/customize/integrations"],
  ["/craft/v1/apps/admin", "/admin/integrations"],
  ["/craft/v1/apps/manage", "/admin/integrations"],
  ["/craft/v1/plugins", "/app/customize/integrations"],
  ["/craft/v1/skills", "/app/customize/skills"],
  ["/craft/v1/tasks", "/app/automations"],
  ["/craft/v1/tasks/new", "/app/automations/new"],
  ["/admin/craft/apps", "/admin/integrations"],
  ["/admin/craft/access", "/admin/chat-preferences"],
  ["/admin/craft/preferences", "/admin/chat-preferences"],
  ["/admin/configuration/craft", "/admin/chat-preferences"],
])("old Craft URL %s redirects to the real page %s", async (from, to) => {
  const redirect = firstRedirect(await (await loadConfig()).redirects(), from);

  expect(redirect?.destination).toBe(to);
  expect(redirect?.permanent).toBe(false);
  expect(hasPage(to)).toBe(true);
});

test.each([
  [
    "/craft/v1/tasks/7f1c",
    "/app/automations/:taskId",
    "app/automations/[taskId]",
  ],
  [
    "/craft/v1/tasks/7f1c/edit",
    "/app/automations/:taskId/edit",
    "app/automations/[taskId]/edit",
  ],
  ["/app/scheduled-tasks", "/app/automations/:path*", "app/automations"],
  [
    "/app/scheduled-tasks/7f1c/edit",
    "/app/automations/:path*",
    "app/automations/[taskId]/edit",
  ],
])("old task URL %s keeps the task id", async (from, to, page) => {
  const redirect = firstRedirect(await (await loadConfig()).redirects(), from);

  expect(redirect?.destination).toBe(to);
  expect(redirect?.permanent).toBe(false);
  expect(existsSync(path.join(APP_DIR, page, "page.tsx"))).toBe(true);
});
