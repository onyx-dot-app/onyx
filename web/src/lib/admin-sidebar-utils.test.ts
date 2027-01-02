import {
  ADMIN_ROUTES,
  matchAdminRoute,
  type AdminRouteEntry,
  type FeatureFlags,
} from "@/lib/admin-routes";
import { buildItems, groupBySection } from "@/lib/admin-sidebar-utils";
import { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import type { Settings } from "@/lib/settings/types";
import { Permission } from "@/lib/types";
import { Tier } from "@/lib/tiers/types";

const flags: FeatureFlags = {
  vectorDbEnabled: true,
  enableCloud: false,
  tier: Tier.COMMUNITY,
  customAnalyticsEnabled: false,
  hasSubscription: false,
  isPlayground: false,
  hooksEnabled: false,
  queryHistoryEnabled: false,
};

test("offers Upgrade Plan to an admin without a subscription", () => {
  const items = buildItems([Permission.FULL_ADMIN_PANEL_ACCESS], flags, null);
  expect(items.map((item) => item.nameId)).toContain("upgradePlan");
});

test("hides Plans & Billing and Upgrade Plan on the playground", () => {
  const playground: FeatureFlags = { ...flags, isPlayground: true };
  const items = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    playground,
    null
  );
  expect(items.map((item) => item.nameId)).not.toContain("upgradePlan");
  expect(items.map((item) => item.link)).not.toContain(
    ADMIN_ROUTES.BILLING.path
  );

  const subscribed: FeatureFlags = { ...playground, hasSubscription: true };
  const links = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    subscribed,
    null
  ).map((item) => item.link);
  expect(links).not.toContain(ADMIN_ROUTES.BILLING.path);
});

test("shows Integrations to an action manager", () => {
  expect(
    buildItems([Permission.MANAGE_ACTIONS], flags, null).map((item) => ({
      nameId: item.nameId,
      link: item.link,
      sectionId: item.sectionId,
    }))
  ).toEqual([
    {
      nameId: "integrations",
      link: "/admin/integrations",
      sectionId: "agentsAndPlugins",
    },
  ]);
});

test("omits Integrations without action management access", () => {
  const links = buildItems([Permission.MANAGE_AGENTS], flags, null).map(
    (item) => item.link
  );
  expect(links).toEqual(["/admin/agents"]);
});

test("shows Default Models to an LLM manager", () => {
  const links = buildItems([Permission.MANAGE_LLMS], flags, null).map(
    (item) => item.link
  );
  expect(links).toContain("/admin/default-models");
});

test("marks no entry as beta", () => {
  const betaLinks = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    flags,
    null
  )
    .filter((item) => item.beta)
    .map((item) => item.link);
  expect(betaLinks).toEqual([]);
});

test("Agents & Plugins holds Agents, Skills, Integrations and Plugins", () => {
  const links = buildItems([Permission.FULL_ADMIN_PANEL_ACCESS], flags, null)
    .filter((item) => item.sectionId === "agentsAndPlugins")
    .map((item) => item.link);
  expect(links).toEqual([
    "/admin/agents",
    "/admin/skills",
    "/admin/integrations",
    "/admin/plugins",
  ]);
});

test("Apps and Artifacts follows Agents & Plugins and holds Artifacts", () => {
  const items = buildItems([Permission.FULL_ADMIN_PANEL_ACCESS], flags, null);
  const sections = groupBySection(items).map((group) => group.sectionId);
  expect(sections[sections.indexOf("agentsAndPlugins") + 1]).toBe(
    "appsAndArtifacts"
  );
  expect(
    items
      .filter((item) => item.sectionId === "appsAndArtifacts")
      .map((item) => ({ nameId: item.nameId, link: item.link }))
  ).toEqual([{ nameId: "artifacts", link: "/admin/artifacts" }]);
});

test("omits Artifacts without full admin access", () => {
  const links = buildItems([Permission.MANAGE_AGENTS], flags, null).map(
    (item) => item.link
  );
  expect(links).not.toContain("/admin/artifacts");
});

test("has no MCP Actions or OpenAPI Actions entries", () => {
  const links = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    flags,
    null
  ).map((item) => item.link);
  expect(links).not.toContain("/admin/mcp-actions");
  expect(links).not.toContain("/admin/openapi-actions");
});

test("Channels holds the Slack and Discord bots", () => {
  const items = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    { ...flags, tier: Tier.ENTERPRISE, hooksEnabled: true },
    null
  );
  const section = (link: string) =>
    items.find((item) => item.link === link)?.sectionId;
  expect(
    items
      .filter((item) => item.sectionId === "channels")
      .map((item) => item.nameId)
  ).toEqual(["slackBot", "discordBot"]);
  expect(section("/admin/service-accounts")).toBe("permissions");
  expect(section("/admin/hooks")).toBe("organization");
});

test.each(["/admin/integrations", "/admin/integrations/7"])(
  "gates %s with action management permission",
  (pathname) => {
    expect(matchAdminRoute(pathname)?.requiredPermission).toBe(
      Permission.MANAGE_ACTIONS
    );
  }
);

test("shows Skills only to full admins", () => {
  expect(
    buildItems([Permission.FULL_ADMIN_PANEL_ACCESS], flags, null).map(
      (item) => item.link
    )
  ).toContain("/admin/skills");
  expect(
    buildItems([Permission.MANAGE_PLUGINS], flags, null).map(
      (item) => item.link
    )
  ).not.toContain("/admin/skills");
});

test("a restricted page stays reachable and is marked on the playground", () => {
  const playground: FeatureFlags = { ...flags, isPlayground: true };
  // SAFETY: buildItems reads only the fields given here.
  const settings = {
    playground_restrictions: [
      PlaygroundRestrictedFeature.SCIM,
      PlaygroundRestrictedFeature.SSO,
    ],
  } as Settings;
  const items = buildItems(
    [Permission.FULL_ADMIN_PANEL_ACCESS],
    playground,
    settings
  );
  const scim = items.find((item) => item.link === ADMIN_ROUTES.SCIM.path);
  // SCIM is Enterprise-only and the tier is Community, but the restriction
  // wins: the page renders read-only under the notice, so it is not disabled.
  expect(scim).toMatchObject({
    disabled: false,
    restrictedFeatureKey: PlaygroundRestrictedFeature.SCIM,
  });
  const sso = items.find(
    (item) => item.link === ADMIN_ROUTES.SSO_PROVIDERS.path
  );
  expect(sso).toMatchObject({
    disabled: false,
    restrictedFeatureKey: PlaygroundRestrictedFeature.SSO,
  });
  const theme = items.find((item) => item.link === ADMIN_ROUTES.THEME.path);
  expect(theme).toMatchObject({ disabled: true });
  expect(theme?.restrictedFeatureKey).toBeUndefined();
});

test("off the playground the tier decides and nothing is restricted", () => {
  const items = buildItems([Permission.FULL_ADMIN_PANEL_ACCESS], flags, null);
  const scim = items.find((item) => item.link === ADMIN_ROUTES.SCIM.path);
  expect(scim).toMatchObject({ disabled: true });
  expect(items.every((item) => item.restrictedFeatureKey === undefined)).toBe(
    true
  );
});

test("every feature the server can restrict has a page, a toggle or a form option", () => {
  // SAFETY: ADMIN_ROUTES satisfies Record<string, AdminRouteEntry>.
  const routes = Object.values(ADMIN_ROUTES) as AdminRouteEntry[];
  const onPages = new Set(
    routes
      .map((route) => route.featureKey)
      .filter((feature) => feature !== undefined)
  );
  const toggles = [PlaygroundRestrictedFeature.ANONYMOUS_ACCESS];
  const formOptions = [PlaygroundRestrictedFeature.RECURSIVE_CRAWL];
  for (const feature of Object.values(PlaygroundRestrictedFeature)) {
    expect(
      onPages.has(feature) ||
        toggles.includes(feature) ||
        formOptions.includes(feature)
    ).toBe(true);
  }
});
