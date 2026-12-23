export const CUSTOMIZE_TABS = [
  "agents",
  "skills",
  "integrations",
  "plugins",
] as const;

export type CustomizeTab = (typeof CUSTOMIZE_TABS)[number];

const CUSTOMIZE_PATH = "/app/customize";

export function customizeTabHref(
  tab: CustomizeTab
): `/app/customize/${CustomizeTab}` {
  return `${CUSTOMIZE_PATH}/${tab}`;
}

export function agentHref(agentId: number): `/app/customize/agents/${string}` {
  return `/app/customize/agents/${agentId}`;
}

export function adminAgentHref(agentId: number): `/admin/agents/${number}` {
  return `/admin/agents/${agentId}`;
}

/** An agent's page under the agents list of a panel. */
export function agentPageHref(
  agentId: number,
  panel: CustomizePanel
): `/admin/agents/${number}` | `/app/customize/agents/${string}` {
  return panel === "admin" ? adminAgentHref(agentId) : agentHref(agentId);
}

/** The create page of a panel's agents list. */
export function newAgentHref(
  panel: CustomizePanel
): "/admin/agents/new" | "/app/customize/agents/new" {
  return panel === "admin" ? "/admin/agents/new" : "/app/customize/agents/new";
}

/** An agent's page under the agents list of a panel, on one of its tabs. */
export function agentPageTabHref(
  agentId: number,
  panel: CustomizePanel,
  tab: AgentPageTab
):
  | ReturnType<typeof agentPageHref>
  | `${ReturnType<typeof agentPageHref>}?tab=${AgentPageTab}` {
  const path = agentPageHref(agentId, panel);
  return tab === "overview" ? path : `${path}?tab=${tab}`;
}

/** An agent's page with the editor of a tab open. */
export function agentEditHref(
  agentId: number,
  panel: CustomizePanel,
  tab: AgentEditableTab = "overview"
): `${ReturnType<typeof agentPageHref>}?tab=${AgentEditableTab}&edit=1` {
  return `${agentPageHref(agentId, panel)}?tab=${tab}&edit=1`;
}

/** The tabs of an agent's page that an editor changes in place. */
export const AGENT_EDITABLE_TABS = [
  "overview",
  "instructions",
  "knowledge",
  "tools",
  "settings",
] as const;

export type AgentEditableTab = (typeof AGENT_EDITABLE_TABS)[number];

export type AgentPageTab = AgentEditableTab | "activity";

export function isAgentEditableTab(value: string): value is AgentEditableTab {
  return AGENT_EDITABLE_TABS.some((tab) => tab === value);
}

export function parseAgentPageTab(value: string | null): AgentPageTab {
  if (value === "activity") return value;
  return value !== null && isAgentEditableTab(value) ? value : "overview";
}

export function skillHref(skillId: string): `/app/customize/skills/${string}` {
  return `/app/customize/skills/${skillId}`;
}

/** A skill of a plugin, on the page of the plugin at `base`: under Plugins
 * in Customize or in the admin panel. */
export function pluginSkillHref<B extends PluginPagePath>(
  base: B,
  path: string,
  tab: "overview" | "contents" = "overview"
): `${B}?skill=${string}` {
  const href = `${base}?skill=${encodeURIComponent(path)}` as const;
  return tab === "contents" ? `${href}&tab=contents` : href;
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

export type PluginPageTab =
  | "overview"
  | "integrations"
  | "hooks"
  | "files"
  | "versions"
  | "activity";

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

/** The URL params that open a subview on a Customize list's own path, such
 * as the Plugins upload and marketplaces pages. A list keeps its search for
 * its crumb only off these, so every such param belongs here. */
export const CUSTOMIZE_SUBVIEW_PARAMS = {
  create: "create",
  marketplaces: "marketplaces",
  requests: "requests",
  policy: "policy",
} as const;

/** The upload page of a Plugins page. */
export function createPluginHref(
  panel: CustomizePanel
): `${ReturnType<typeof pluginsHref>}?${typeof CUSTOMIZE_SUBVIEW_PARAMS.create}=` {
  return `${pluginsHref(panel)}?${CUSTOMIZE_SUBVIEW_PARAMS.create}=`;
}

/** The upload of a new version of a plugin, on the plugin's page. */
export function uploadPluginVersionHref(
  pluginId: string,
  panel: CustomizePanel
): `${PluginPagePath}?upload=` {
  return `${pluginHref(pluginId, undefined, panel)}?upload=`;
}

/** The publish requests page or the policy page of the admin Plugins page. */
export function pluginAdminPageHref(
  page: "requests" | "policy"
): `${ReturnType<typeof pluginsHref>}?${typeof page}=` {
  return `${pluginsHref("admin")}?${CUSTOMIZE_SUBVIEW_PARAMS[page]}=`;
}

/** The marketplaces pages of a Plugins page: the list (empty),
 * the add form (`new`) or one marketplace (its id). */
export function marketplacesHref(
  panel: CustomizePanel,
  view: "new" | (string & {}) = ""
): `${ReturnType<typeof pluginsHref>}?${typeof CUSTOMIZE_SUBVIEW_PARAMS.marketplaces}=${string}` {
  return `${pluginsHref(panel)}?${CUSTOMIZE_SUBVIEW_PARAMS.marketplaces}=${encodeURIComponent(view)}`;
}

export function parsePluginPageTab(value: string | null): PluginPageTab {
  return value === "integrations" ||
    value === "hooks" ||
    value === "files" ||
    value === "versions" ||
    value === "activity"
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

/** The add page of an integrations list: an MCP server or a custom API. */
export function addIntegrationHref(
  start: { kind: "mcp_server" } | { kind: "api" },
  panel: CustomizePanel = "customize"
):
  | "/app/customize/integrations/new"
  | "/admin/integrations/new"
  | `/app/customize/integrations/new?${string}`
  | `/admin/integrations/new?${string}` {
  const path =
    panel === "admin" ? ADMIN_NEW_INTEGRATION_PATH : NEW_INTEGRATION_PATH;
  return start.kind === "mcp_server" ? path : `${path}?kind=api`;
}

/** The directory of the catalog apps that the user can set up from a panel. */
export function browseIntegrationCatalogHref(
  panel: CustomizePanel = "admin"
):
  | `/admin/integrations/new?${string}`
  | `/app/customize/integrations/new?${string}` {
  const path =
    panel === "admin" ? ADMIN_NEW_INTEGRATION_PATH : NEW_INTEGRATION_PATH;
  return `${path}?browse=1`;
}

/** The setup page of a catalog entry. Each visit sets up a new integration
 * from the entry: in Customize, the user's own. */
export function setUpCatalogEntryHref(
  key: string,
  panel: CustomizePanel = "admin"
):
  | `/admin/integrations/new?${string}`
  | `/app/customize/integrations/new?${string}` {
  const path =
    panel === "admin" ? ADMIN_NEW_INTEGRATION_PATH : NEW_INTEGRATION_PATH;
  return `${path}?${new URLSearchParams({ catalog: key })}`;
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
  /** The plugin page to open after the save: the plugin that needs it. */
  returnTo?: PluginPagePath;
}

/** The admin add page with the fields filled in. */
export function newIntegrationHref(
  prefill: NewIntegrationPrefill
): `/admin/integrations/new?${string}` {
  const params = new URLSearchParams({
    name: prefill.name,
    server_url: prefill.serverUrl,
    transport: prefill.transport,
  });
  if (prefill.returnTo) params.set("return_to", prefill.returnTo);
  return `${ADMIN_NEW_INTEGRATION_PATH}?${params.toString()}`;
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
    // Only a plugin page, so the link cannot send the user to another site.
    returnTo: returnTo && isPluginPagePath(returnTo) ? returnTo : undefined,
  };
}
