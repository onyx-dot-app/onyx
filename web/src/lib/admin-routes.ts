import { PlaygroundRestrictedFeature } from "@/lib/playground/types";
import { Permission } from "@/lib/types";
import { Tier } from "@/lib/tiers/types";
import { IconFunctionComponent } from "@opal/types";
import {
  SvgLink,
  SvgBlocks,
  SvgActivity,
  SvgArrowExchange,
  SvgAudio,
  SvgShareWebhook,
  SvgBarChart,
  SvgBubbleText,
  SvgClipboard,
  SvgCpu,
  SvgDownload,
  SvgHardDrive,
  SvgEmpty,
  SvgFileText,
  SvgFiles,
  SvgGlobe,
  SvgHistory,
  SvgImage,
  SvgLinkedDots,
  SvgOnyxOctagon,
  SvgPaintBrush,
  SvgProgressBars,
  SvgPieChart,
  SvgPlug,
  SvgSearchMenu,
  SvgServer,
  SvgShield,
  SvgSliders,
  SvgTerminal,
  SvgThumbsUp,
  SvgUser,
  SvgUserCheck,
  SvgUserKey,
  SvgUserSync,
  SvgUsers,
  SvgWallet,
  SvgZoomIn,
  SvgDiscord,
  SvgSlack,
} from "@opal/icons";

export interface FeatureFlags {
  vectorDbEnabled: boolean;
  enableCloud: boolean;
  tier: Tier | undefined;
  customAnalyticsEnabled: boolean;
  hasSubscription: boolean;
  // The playground has no billing: the trial is free and sales handles the rest.
  isPlayground: boolean;
  hooksEnabled: boolean;
  queryHistoryEnabled: boolean;
  craftAvailable: boolean;
}

/**
 * Declarative metadata for a single admin-panel route. Drives both the
 * sidebar (in `admin-sidebar-utils.ts`) and the per-page permission gate
 * (in `ClientLayout.tsx`).
 *
 * Fields:
 * - `path`: Route path. Used for matching the current pathname (via
 *   `pathname.startsWith(path)`) and as the link target in the sidebar.
 * - `icon`: Icon shown next to the sidebar label.
 * - `title`: Human-readable page title (currently used for documentation
 *   and potential future page headers).
 * - `sidebarLabel`: Text shown in the sidebar. **An empty string means the
 *   route is permission-gated and layout-matched but does not render in the
 *   sidebar** (e.g. deep-link-only or hidden admin tools like `/admin/debug`).
 * - `requiredPermission`: The single `Permission` token the user must hold
 *   to access this route. `FULL_ADMIN_PANEL_ACCESS` overrides every other
 *   permission. There is no "any-of" — gate only on a single token.
 * - `section`: Sidebar grouping label. **An empty string places the route in
 *   the unlabeled (default) section.**
 * - `requiredTier`: Tier the workspace must be on for the route to be active.
 *   `null` means no tier requirement (always enabled). `Tier.BUSINESS` or
 *   `Tier.ENTERPRISE` cause the sidebar entry to be rendered disabled with an
 *   upsell tooltip when the current workspace tier is lower; the route still
 *   resolves so deep-linking continues to work for the EE gate UI.
 * - `visibleWhen`: Optional feature-flag predicate. **`null` means always
 *   visible (subject to the permission and tier checks above).** When
 *   provided, the predicate is evaluated against the resolved feature flags;
 *   returning `false` hides the route from the sidebar.
 * - `beta`: Shows a Beta tag on the sidebar entry.
 */
export interface AdminRouteEntry {
  path: string;
  icon: IconFunctionComponent;
  title: string;
  sidebarLabel: string;
  requiredPermission: Permission;
  section: string;
  requiredTier: Tier | null;
  visibleWhen: ((flags: FeatureFlags) => boolean) | null;
  beta?: boolean;
  /**
   * The feature this page configures. Set today only on the pages the
   * playground can restrict: when the server lists the key in
   * `playground_restrictions`, the page renders read-only under the
   * playground notice and the sidebar marks it (`PlaygroundRestrictedPage`).
   * Give other pages a key when something needs it.
   */
  featureKey?: PlaygroundRestrictedFeature;
}

export const ADMIN_ROUTES = {
  // ── System Configuration (unlabeled section) ──────────────────────
  LLM_MODELS: {
    path: "/admin/language-models",
    featureKey: PlaygroundRestrictedFeature.LLM_PROVIDERS,
    icon: SvgCpu,
    title: "Language Models",
    sidebarLabel: "Language Models",
    requiredPermission: Permission.MANAGE_LLMS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  DECISION_MODELS: {
    path: "/admin/decision-models",
    icon: SvgUserCheck,
    title: "Decision Models",
    sidebarLabel: "Decision Models",
    requiredPermission: Permission.MANAGE_LLMS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
    beta: true,
  },
  WEB_SEARCH: {
    path: "/admin/web-search",
    icon: SvgGlobe,
    title: "Web Search",
    sidebarLabel: "Web Search",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  IMAGE_GENERATION: {
    path: "/admin/image-generation",
    featureKey: PlaygroundRestrictedFeature.LLM_PROVIDERS,
    icon: SvgImage,
    title: "Image Generation",
    sidebarLabel: "Image Generation",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  VOICE: {
    path: "/admin/voice",
    icon: SvgAudio,
    title: "Voice",
    sidebarLabel: "Voice",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  CODE_INTERPRETER: {
    path: "/admin/code-interpreter",
    icon: SvgTerminal,
    title: "Code Interpreter",
    sidebarLabel: "Code Interpreter",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  CHAT_PREFERENCES: {
    path: "/admin/chat-preferences",
    icon: SvgBubbleText,
    title: "Chat Preferences",
    sidebarLabel: "Chat Preferences",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  LLM_GATEWAY: {
    path: "/admin/llm-gateway",
    featureKey: PlaygroundRestrictedFeature.LLM_GATEWAY,
    icon: SvgGlobe,
    title: "LLM Gateway",
    sidebarLabel: "LLM Gateway",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  // ── Craft ─────────────────────────────────────────────────────────
  CRAFT_ACCESS: {
    path: "/admin/craft/access",
    icon: SvgUserCheck,
    title: "Access",
    sidebarLabel: "Access",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Craft",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.craftAvailable,
  },
  CRAFT_APPS: {
    path: "/admin/craft/apps",
    icon: SvgPlug,
    title: "Apps",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Craft",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.craftAvailable,
  },
  CRAFT_PREFERENCES: {
    path: "/admin/craft/preferences",
    icon: SvgSliders,
    title: "Preferences",
    sidebarLabel: "Preferences",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Craft",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.craftAvailable,
  },
  CUSTOM_ANALYTICS: {
    path: "/admin/performance/custom-analytics",
    featureKey: PlaygroundRestrictedFeature.WHITELABEL,
    icon: SvgBarChart,
    title: "Custom Analytics",
    sidebarLabel: "Custom Analytics",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: Tier.ENTERPRISE,
    visibleWhen: (f: FeatureFlags) =>
      !f.enableCloud && f.customAnalyticsEnabled,
  },

  // ── Agents & Plugins ──────────────────────────────────────────────
  AGENTS: {
    path: "/admin/agents",
    icon: SvgOnyxOctagon,
    title: "Agents",
    sidebarLabel: "Agents",
    requiredPermission: Permission.MANAGE_AGENTS,
    section: "Agents & Plugins",
    requiredTier: null,
    visibleWhen: null,
  },
  SKILLS: {
    path: "/admin/skills",
    icon: SvgBlocks,
    title: "Skills",
    sidebarLabel: "Skills",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Agents & Plugins",
    requiredTier: null,
    visibleWhen: null,
  },
  INTEGRATIONS: {
    path: "/admin/integrations",
    icon: SvgLink,
    title: "Integrations",
    sidebarLabel: "Integrations",
    requiredPermission: Permission.MANAGE_ACTIONS,
    section: "Agents & Plugins",
    requiredTier: null,
    visibleWhen: null,
  },
  PLUGINS: {
    path: "/admin/plugins",
    icon: SvgPlug,
    title: "Plugins",
    sidebarLabel: "Plugins",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Agents & Plugins",
    requiredTier: null,
    visibleWhen: null,
  },

  // ── Documents & Knowledge ─────────────────────────────────────────
  CONNECTORS: {
    path: "/admin/connectors",
    icon: SvgLinkedDots,
    title: "Connectors",
    sidebarLabel: "Connectors",
    requiredPermission: Permission.MANAGE_CONNECTORS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  DOCUMENT_SETS: {
    path: "/admin/documents/sets",
    icon: SvgFiles,
    title: "Document Sets",
    sidebarLabel: "Document Sets",
    requiredPermission: Permission.MANAGE_DOCUMENT_SETS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  DOCUMENT_EXPLORER: {
    path: "/admin/documents/explorer",
    icon: SvgZoomIn,
    title: "Document Explorer",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  DOCUMENT_FEEDBACK: {
    path: "/admin/documents/feedback",
    icon: SvgThumbsUp,
    title: "Document Feedback",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  INDEX_SETTINGS: {
    path: "/admin/index-settings",
    featureKey: PlaygroundRestrictedFeature.EMBEDDING,
    icon: SvgSearchMenu,
    title: "Index Settings",
    sidebarLabel: "Index Settings",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled && !f.enableCloud,
  },
  DOCUMENT_PROCESSING: {
    path: "/admin/document-processing",
    icon: SvgFileText,
    title: "Document Processing",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  INDEXING_STATUS: {
    path: "/admin/indexing-status",
    icon: SvgProgressBars,
    title: "Indexing Status",
    sidebarLabel: "Indexing Status",
    requiredPermission: Permission.MANAGE_CONNECTORS,
    section: "Documents & Knowledge",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.vectorDbEnabled,
  },
  // ── Channels ──────────────────────────────────────────────────────
  SLACK_BOTS: {
    path: "/admin/bots",
    icon: SvgSlack,
    title: "Slack Bot",
    sidebarLabel: "Slack Bot",
    requiredPermission: Permission.MANAGE_BOTS,
    section: "Channels",
    requiredTier: null,
    visibleWhen: null,
  },
  DISCORD_BOTS: {
    path: "/admin/discord-bot",
    icon: SvgDiscord,
    title: "Discord Bot",
    sidebarLabel: "Discord Bot",
    requiredPermission: Permission.MANAGE_BOTS,
    section: "Channels",
    requiredTier: null,
    visibleWhen: null,
  },

  // ── Permissions ───────────────────────────────────────────────────
  USERS: {
    path: "/admin/users",
    icon: SvgUser,
    title: "Users & Requests",
    sidebarLabel: "Users",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Permissions",
    requiredTier: null,
    visibleWhen: null,
  },
  GROUPS: {
    path: "/admin/groups",
    icon: SvgUsers,
    title: "Manage User Groups",
    sidebarLabel: "Groups",
    requiredPermission: Permission.MANAGE_USER_GROUPS,
    section: "Permissions",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  SCIM: {
    path: "/admin/scim",
    featureKey: PlaygroundRestrictedFeature.SCIM,
    icon: SvgUserSync,
    title: "SCIM",
    sidebarLabel: "SCIM",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Permissions",
    requiredTier: Tier.ENTERPRISE,
    visibleWhen: null,
  },
  API_KEYS: {
    path: "/admin/service-accounts",
    featureKey: PlaygroundRestrictedFeature.SERVICE_ACCOUNT_KEYS,
    icon: SvgUserKey,
    title: "Service Accounts",
    sidebarLabel: "Service Accounts",
    requiredPermission: Permission.MANAGE_SERVICE_ACCOUNT_API_KEYS,
    section: "Permissions",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  OAUTH_TEST: {
    path: "/admin/oauth-test",
    icon: SvgUserKey,
    title: "OAuth Test",
    // Deep-link only — main never lists it in the sidebar.
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },

  // ── Organization ──────────────────────────────────────────────────
  BILLING: {
    path: "/admin/billing",
    icon: SvgWallet,
    title: "Plans & Billing",
    sidebarLabel: "Plans & Billing",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Organization",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => f.hasSubscription && !f.isPlayground,
  },
  THEME: {
    path: "/admin/theme",
    featureKey: PlaygroundRestrictedFeature.WHITELABEL,
    icon: SvgPaintBrush,
    title: "Appearance & Theming",
    sidebarLabel: "Appearance & Theming",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Organization",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  SECURITY_HARDENING: {
    path: "/admin/security",
    icon: SvgShield,
    title: "Security & Hardening",
    sidebarLabel: "Security & Hardening",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Organization",
    requiredTier: null,
    visibleWhen: null,
  },
  // Business tier gates having *multiple* providers, inside the page itself,
  // not reaching it.
  SSO_PROVIDERS: {
    path: "/admin/sso-providers",
    featureKey: PlaygroundRestrictedFeature.SSO,
    icon: SvgUserKey,
    title: "SSO Providers",
    sidebarLabel: "SSO Providers",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Organization",
    requiredTier: null,
    visibleWhen: null,
  },

  HOOKS: {
    path: "/admin/hooks",
    featureKey: PlaygroundRestrictedFeature.HOOKS,
    icon: SvgShareWebhook,
    title: "Hook Extensions",
    sidebarLabel: "Hook Extensions",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Organization",
    requiredTier: Tier.ENTERPRISE,
    visibleWhen: (f: FeatureFlags) => f.hooksEnabled,
  },

  // ── Usage ─────────────────────────────────────────────────────────
  USAGE: {
    path: "/admin/performance/usage",
    icon: SvgPieChart,
    title: "Usage",
    sidebarLabel: "Usage",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  SPENDING_LIMITS: {
    path: "/admin/spending-limits",
    icon: SvgWallet,
    title: "Spending Limits",
    sidebarLabel: "Spending Limits",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: Tier.ENTERPRISE,
    visibleWhen: null,
  },
  WORKSPACE_ANALYTICS: {
    path: "/admin/performance/analytics",
    icon: SvgActivity,
    title: "Analytics",
    sidebarLabel: "Analytics",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: Tier.BUSINESS,
    visibleWhen: null,
  },
  QUERY_HISTORY: {
    path: "/admin/performance/query-history",
    icon: SvgHistory,
    title: "Query History",
    sidebarLabel: "Query History",
    requiredPermission: Permission.READ_QUERY_HISTORY,
    section: "Usage",
    requiredTier: Tier.BUSINESS,
    visibleWhen: (f: FeatureFlags) => f.queryHistoryEnabled,
  },
  // Tracing config is not supported on multi-tenant cloud.
  TRACING: {
    path: "/admin/tracing",
    icon: SvgBarChart,
    title: "Tracing",
    sidebarLabel: "Tracing",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => !f.enableCloud,
  },
  // Log export reads container-local files; not applicable on multi-tenant cloud.
  EXPORT_LOGS: {
    path: "/admin/export-logs",
    featureKey: PlaygroundRestrictedFeature.LOG_EXPORT,
    icon: SvgDownload,
    title: "Export Logs",
    sidebarLabel: "Export Logs",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: Tier.ENTERPRISE,
    visibleWhen: (f: FeatureFlags) => !f.enableCloud,
  },
  // Cloud shares the search cluster across tenants, so it has no status page.
  // The sandbox node registry is cluster-wide; not on multi-tenant cloud.
  SANDBOX_STATUS: {
    path: "/admin/sandbox",
    icon: SvgServer,
    title: "Sandbox Status",
    sidebarLabel: "Sandbox Status",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: null,
    visibleWhen: (f: FeatureFlags) => !f.enableCloud,
  },
  SERVICE_STATUS: {
    path: "/admin/service-status",
    icon: SvgHardDrive,
    title: "Service Status",
    sidebarLabel: "Service Status",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "Usage",
    requiredTier: Tier.BUSINESS,
    visibleWhen: (f: FeatureFlags) => !f.enableCloud,
  },

  // ── Other (admin-only) ────────────────────────────────────────────
  STANDARD_ANSWERS: {
    path: "/admin/standard-answer",
    featureKey: PlaygroundRestrictedFeature.STANDARD_ANSWERS,
    icon: SvgClipboard,
    title: "Standard Answers",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },

  // ── Prefix-only entries (layout matching, not sidebar items) ──────
  DOCUMENTS: {
    path: "/admin/documents",
    icon: SvgEmpty,
    title: "",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
  PERFORMANCE: {
    path: "/admin/performance",
    icon: SvgEmpty,
    title: "",
    sidebarLabel: "",
    requiredPermission: Permission.FULL_ADMIN_PANEL_ACCESS,
    section: "",
    requiredTier: null,
    visibleWhen: null,
  },
} as const satisfies Record<string, AdminRouteEntry>;

/**
 * Helper that converts a route entry into the `{ name, icon, link }`
 * shape expected by the sidebar.
 */
export function sidebarItem(route: AdminRouteEntry) {
  return { name: route.sidebarLabel, icon: route.icon, link: route.path };
}

/**
 * Connector/indexing admin route prefixes that need a vector DB. In Lite mode
 * these render an informational notice instead of their normal content.
 */
export const VECTOR_DB_REQUIRED_ROUTE_PREFIXES: readonly string[] = [
  ADMIN_ROUTES.INDEXING_STATUS.path,
  ADMIN_ROUTES.CONNECTORS.path,
  // Covers /sets, /explorer, and /feedback — all require a vector DB.
  ADMIN_ROUTES.DOCUMENTS.path,
  ADMIN_ROUTES.INDEX_SETTINGS.path,
  "/admin/connector",
  "/admin/federated",
];

export function isVectorDbRequiredRoute(pathname: string): boolean {
  return VECTOR_DB_REQUIRED_ROUTE_PREFIXES.some((prefix) =>
    pathname.startsWith(prefix)
  );
}

/**
 * The admin route whose path is the longest prefix of `pathname`, or undefined if none
 * matches. Detail sub-pages covered by no entry return undefined, so the per-page gate
 * leaves them alone rather than default-denying.
 */
export function matchAdminRoute(pathname: string): AdminRouteEntry | undefined {
  let match: AdminRouteEntry | undefined;
  for (const route of Object.values(ADMIN_ROUTES) as AdminRouteEntry[]) {
    if (pathname === route.path || pathname.startsWith(route.path + "/")) {
      if (!match || route.path.length > match.path.length) match = route;
    }
  }
  return match;
}
