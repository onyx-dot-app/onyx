export const CUSTOMIZE_TABS = ["skills", "integrations", "plugins"] as const;

export type CustomizeTab = (typeof CUSTOMIZE_TABS)[number];

export const CUSTOMIZE_PATH = "/app/customize";

/** A Customize tab, open on one catalog source when `source` is set. */
export function customizeTabHref(
  tab: CustomizeTab,
  source?: string
):
  | `/app/customize/${CustomizeTab}`
  | `/app/customize/${CustomizeTab}?source=${string}` {
  const path = `/app/customize/${tab}` as const;
  return source ? `${path}?source=${encodeURIComponent(source)}` : path;
}

/** The full list of what the user installed from a Customize tab. */
export function installedHref(
  tab: CustomizeTab
): `/app/customize/${CustomizeTab}/installed` {
  return `/app/customize/${tab}/installed`;
}

export function skillHref(skillId: string): `/app/customize/skills/${string}` {
  return `/app/customize/skills/${skillId}`;
}

/** A skill of a plugin: under Skills in Customize, and on the plugin's
 * page in the admin panel. */
export function pluginSkillHref(
  pluginId: string,
  path: string,
  panel: CustomizePanel = "customize"
):
  | `/app/customize/skills/${string}?skill=${string}`
  | `/admin/plugins/${string}?skill=${string}` {
  const skill = encodeURIComponent(path);
  return panel === "admin"
    ? `/admin/plugins/${pluginId}?skill=${skill}`
    : `${skillHref(pluginId)}?skill=${skill}`;
}

export function adminSkillHref(skillId: string): `/admin/skills/${string}` {
  return `/admin/skills/${skillId}`;
}

/** The skills list of a panel. */
export function skillsHref(
  panel: CustomizePanel
): "/admin/skills" | "/app/customize/skills" {
  return panel === "admin" ? "/admin/skills" : "/app/customize/skills";
}

/** A skill's page under the skills list of a panel. */
export function skillPageHref(
  skillId: string,
  panel: CustomizePanel
): `/admin/skills/${string}` | `/app/customize/skills/${string}` {
  return panel === "admin" ? adminSkillHref(skillId) : skillHref(skillId);
}

/** The skill editor page of a skills list, from a staged draft
 * when there is one. */
export function newSkillHref(
  draftId?: string,
  panel: CustomizePanel = "customize"
): `/admin/skills/new${string}` | `/app/customize/skills/new${string}` {
  const path = `${skillsHref(panel)}/new` as const;
  return draftId ? `${path}?draft=${encodeURIComponent(draftId)}` : path;
}

/** The skill upload page of a skills list. */
export function uploadSkillHref(
  panel: CustomizePanel = "customize"
): "/admin/skills/new?upload=" | "/app/customize/skills/new?upload=" {
  return `${skillsHref(panel)}/new?upload=`;
}

export type PluginPageTab = "overview" | "skills" | "integrations" | "versions";

/** Which panel a shared skill or plugin page sits in. */
export type CustomizePanel = "customize" | "admin";

export function pluginHref(
  pluginId: string,
  tab?: PluginPageTab,
  panel: CustomizePanel = "customize"
): PluginPagePath {
  const path: PluginPagePath =
    panel === "admin"
      ? `/admin/plugins/${pluginId}`
      : `/app/customize/plugins/${pluginId}`;
  return tab && tab !== "overview" ? `${path}?tab=${tab}` : path;
}

export function pluginsHref(
  panel: CustomizePanel
): "/admin/plugins" | "/app/customize/plugins" {
  return panel === "admin" ? "/admin/plugins" : "/app/customize/plugins";
}

/** The upload page of a Plugins page. */
export function createPluginHref(
  panel: CustomizePanel
): `${ReturnType<typeof pluginsHref>}?create=` {
  return `${pluginsHref(panel)}?create=`;
}

/** The marketplaces pages of a Plugins page: the list (empty),
 * the add form (`new`) or one marketplace (its id). */
export function marketplacesHref(
  panel: CustomizePanel,
  view: "new" | (string & {}) = ""
): `${ReturnType<typeof pluginsHref>}?marketplaces=${string}` {
  return `${pluginsHref(panel)}?marketplaces=${encodeURIComponent(view)}`;
}

const PLUGIN_ID =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** A plugin id is a UUID. */
export function isPluginId(value: string): boolean {
  return PLUGIN_ID.test(value);
}

export function parsePluginPageTab(value: string | null): PluginPageTab {
  return value === "skills" || value === "integrations" || value === "versions"
    ? value
    : "overview";
}

export function integrationHref(
  integrationId: number
): `/app/customize/integrations/${string}` {
  return `/app/customize/integrations/${integrationId}`;
}

const NEW_INTEGRATION_PATH = "/app/customize/integrations/new";
const ADMIN_NEW_INTEGRATION_PATH = "/admin/integrations/new";

/** The add page of an integrations list: an MCP server, a
 * custom API, or one catalog app (Customize only). */
export function addIntegrationHref(
  start:
    | { kind: "mcp_server" }
    | { kind: "api" }
    | { kind: "preset"; id: string },
  panel: CustomizePanel = "customize"
):
  | "/app/customize/integrations/new"
  | "/admin/integrations/new"
  | `/app/customize/integrations/new?${string}`
  | `/admin/integrations/new?${string}` {
  const path =
    panel === "admin" ? ADMIN_NEW_INTEGRATION_PATH : NEW_INTEGRATION_PATH;
  if (start.kind === "mcp_server") return path;
  const params = new URLSearchParams(
    start.kind === "api" ? { kind: "api" } : { preset: start.id }
  );
  return `${path}?${params.toString()}`;
}

export type PluginPagePath =
  | `/app/customize/plugins/${string}`
  | `/admin/plugins/${string}`;

export function isPluginPagePath(path: string): path is PluginPagePath {
  return (
    path.startsWith("/app/customize/plugins/") ||
    path.startsWith("/admin/plugins/")
  );
}

export interface NewIntegrationPrefill {
  name: string;
  serverUrl: string;
  transport: "STREAMABLE_HTTP" | "SSE";
  /** Preset the owner to the organization (admin page only). */
  forOrganization?: boolean;
  /** The plugin page to open after the save: the plugin that needs it. */
  returnTo?: PluginPagePath;
}

/** The add page with the fields filled in. `admin` opens the admin page,
 * where the owner can be the organization. */
export function newIntegrationHref(
  prefill: NewIntegrationPrefill,
  admin = false
):
  | `/app/customize/integrations/new?${string}`
  | `/admin/integrations/new?${string}` {
  const params = new URLSearchParams({
    name: prefill.name,
    server_url: prefill.serverUrl,
    transport: prefill.transport,
  });
  if (prefill.forOrganization) params.set("owner", "organization");
  if (prefill.returnTo) params.set("return_to", prefill.returnTo);
  return admin
    ? `${ADMIN_NEW_INTEGRATION_PATH}?${params.toString()}`
    : `${NEW_INTEGRATION_PATH}?${params.toString()}`;
}

export function parseNewIntegrationPrefill(
  params: Pick<URLSearchParams, "get">
): NewIntegrationPrefill | null {
  const name = params.get("name");
  const serverUrl = params.get("server_url");
  if (!name || !serverUrl) return null;
  const returnTo = params.get("return_to");
  return {
    name,
    serverUrl,
    transport: params.get("transport") === "SSE" ? "SSE" : "STREAMABLE_HTTP",
    forOrganization: params.get("owner") === "organization",
    // Only a plugin page, so the link cannot send the user to another site.
    returnTo: returnTo && isPluginPagePath(returnTo) ? returnTo : undefined,
  };
}
