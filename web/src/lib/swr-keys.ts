/**
 * Centralized SWR cache key registry.
 *
 * All useSWR calls and mutate() calls should reference these constants
 * instead of inline strings to prevent typos and make key usage greppable.
 *
 * For dynamic keys (e.g. per-ID endpoints), use the builder functions.
 */
import type {
  CCPairRunLevel,
  CCPairRunsQuery,
  CCPairRunStatusGroup,
  CCPairThroughputWindow,
  IndexingConnectorsQuery,
  SyncEntityKind,
} from "@/lib/connectors/types";

/** The query string a runs feed takes, for one pair or the fleet. */
function runsQueryParams(
  query: CCPairRunsQuery,
  ccPairIds: readonly number[] = []
): string {
  const params = new URLSearchParams({
    page_num: String(query.pageNum),
    page_size: String(query.pageSize),
  });
  if (query.since !== null) params.set("since", query.since);
  if (query.until !== null) params.set("until", query.until);
  for (const kind of query.kinds ?? []) params.append("kinds", kind);
  for (const group of query.statusGroups ?? []) {
    params.append("status_groups", group);
  }
  if (query.q) params.set("q", query.q);
  if (query.errors !== null) params.set("errors", query.errors);
  if (query.superseded !== null) {
    params.set("superseded", String(query.superseded));
  }
  if (query.resolved !== null) {
    params.set("resolved", String(query.resolved));
  }
  appendPairIds(params, ccPairIds);
  return params.toString();
}

function throughputParams(
  window: CCPairThroughputWindow,
  bins: number,
  tzOffsetMinutes: number
): string {
  return new URLSearchParams({
    window,
    bins: String(bins),
    tz_offset_minutes: String(tzOffsetMinutes),
  }).toString();
}

/** Narrows a fleet route to these pairs. Empty leaves the backend's scope: readable on the feed, operated on the batch routes. */
function appendPairIds(params: URLSearchParams, ccPairIds: readonly number[]) {
  for (const ccPairId of ccPairIds) {
    params.append("cc_pair_ids", String(ccPairId));
  }
}

const ACTIVITY_RUNS_COUNT_TAG = "activity-runs-count";

function resolvableCountParams(
  level: CCPairRunLevel | null,
  q: string,
  since: string | null,
  until: string | null,
  statusGroups: readonly CCPairRunStatusGroup[] | null,
  ccPairIds: readonly number[] = []
): string {
  const params = new URLSearchParams();
  if (level !== null) params.set("level", level);
  if (q) params.set("q", q);
  if (since) params.set("since", since);
  if (until) params.set("until", until);
  for (const group of statusGroups ?? []) {
    params.append("status_groups", group);
  }
  appendPairIds(params, ccPairIds);
  return params.toString();
}

export const SWR_KEYS = {
  me: "/api/me",

  health: "/api/health",
  serviceStatusOpenSearch: "/api/admin/service-status/opensearch",
  serviceStatusSearches: "/api/admin/service-status/opensearch/searches",
  serviceStatusWorkers: "/api/admin/service-status/workers",
  sandboxStatus: "/api/admin/sandbox/status",
  version: "/api/version",

  suggestedQuestions: (agentId: number, seed: number) =>
    `/api/chat/suggested-questions?agent_id=${agentId}&seed=${seed}`,

  playgroundOnboarding: "/api/playground/onboarding",
  playgroundChecklist: "/api/playground/onboarding/checklist",

  settings: "/api/settings",
  enterpriseSettings: "/api/enterprise-settings",
  customAnalyticsScript: "/api/enterprise-settings/custom-analytics-script",
  authType: "/api/auth/type",
  adminSecuritySettings: "/api/admin/security",
  adminSecurityPinnedFields: "/api/admin/security/pinned-fields",
  adminSecurityPasswordLoginHandoff:
    "/api/admin/security/password-login-handoff",
  adminAuditStatus: "/api/admin/security/audit-status",
  incognitoAvailability: "/api/chat/incognito-availability",
  chatFilePreview: (fileId: string) => `chat-file-preview:${fileId}`,
  chatFileTileText: (fileId: string) => `chat-file-tile-text:${fileId}`,
  chatArtifact: (artifactId: string, version: number | null) =>
    `/api/chat/artifacts/${artifactId}${
      version === null ? "" : `?version=${version}`
    }`,
  hostedPage: (artifactId: string) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}`,
  hostedPageState: (artifactId: string) =>
    `/api/chat/artifacts/${encodeURIComponent(artifactId)}/page`,
  hostedPageShares: (artifactId: string) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}/shares`,
  hostedPageRequests: (artifactId: string) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}/requests`,
  sharedHostedPages: (pageNum: number, pageSize: number) =>
    `/api/chat/shared-pages?page_num=${pageNum}&page_size=${pageSize}`,
  hostedPageComments: (artifactId: string) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}/comments`,
  hostedPageCommentsPage: (
    artifactId: string,
    pageNum: number,
    pageSize: number,
    includeResolved: boolean
  ) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}/comments?page_num=${pageNum}&page_size=${pageSize}${includeResolved ? "&include_resolved=true" : ""}`,
  hostedPageVersion: (artifactId: string, version: number) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}?version=${version}`,
  // One batch holds every version that a page keeps.
  hostedPageVersions: (artifactId: string) =>
    `/api/chat/pages/${encodeURIComponent(artifactId)}/versions?page_num=0&page_size=100`,
  adminHostedPages: "/api/chat/admin/pages",
  hostedPageSearch: "/api/chat/page-search",
  editableHostedPages: "/api/chat/pages",
  pinnedHostedPages: "/api/chat/pinned-pages",
  chromeInstallations: "/api/chat/browser/chrome/installations",
  chatChromeBrowser: (sessionId: string) =>
    `/api/chat/sessions/${encodeURIComponent(sessionId)}/browser/chrome`,
  sharedChatSession: (sessionId: string) =>
    `/api/chat/get-chat-session/${encodeURIComponent(sessionId)}?is_shared=True`,
  sharedChatStatus: (sessionId: string) =>
    `/api/chat/chat-session/${encodeURIComponent(sessionId)}/shared-status`,
  chatSessionStatus: (sessionId: string) =>
    `/api/chat/chat-session/${sessionId}/status`,
  // `shared`: a reader's view of a shared chat's agents
  chatSessionAgents: (sessionId: string, shared = false) =>
    `/api/chat/chat-session/${sessionId}/agents${shared ? "?is_shared=True" : ""}`,
  chatSubagentHistory: (sessionId: string, agentId: string, shared = false) =>
    `/api/chat/chat-session/${sessionId}/agents/${agentId}/history${shared ? "?is_shared=True" : ""}`,
  pendingChatMessages: (sessionId: string) =>
    `/api/chat/chat-session/${sessionId}/pending-messages`,
  maxSelectedDocumentTokens: (personaId: number) =>
    `/api/chat/max-selected-document-tokens?persona_id=${personaId}`,
  adminSsoProviders: "/api/admin/sso/provider",
  adminSsoSignInLocks: "/api/admin/sso/sign-in-locks",
  adminSsoProviderHandoff: (providerId: number) =>
    `/api/admin/sso/provider/${providerId}/handoff`,
  adminSsoProviderTypes: "/api/admin/sso/provider-type",
  adminSsoProviderRedirectUriTemplates:
    "/api/admin/sso/provider-redirect-uri-template",
  adminSsoDomains: "/api/admin/sso/domain",
  // Cache key for the POST /records lookup, keyed by the domains being configured.
  adminSsoDomainRecords: (domains: string[]) => [
    "sso-domain-records",
    ...domains,
  ],

  agents: "/api/persona",
  agent: (agentId: number) => `/api/persona/${agentId}`,
  agentStates: "/api/persona/states",
  defaultAssistantConfig: "/api/admin/default-assistant/configuration",
  agentLabels: "/api/persona/labels",
  adminAgentLabel: (labelId: number) => `/api/admin/persona/label/${labelId}`,
  adminAgents: "/api/admin/agents",
  adminPersona: "/api/admin/persona",

  llmProviders: "/api/llm/provider",
  llmProvidersForAgent: (agentId: number) =>
    `/api/llm/persona/${agentId}/providers`,
  llmProviderModels: (providerId: number) =>
    `/api/llm/provider/${providerId}/models`,
  adminLlmProviders: "/api/admin/llm/provider",
  adminLlmProvidersPaged: "/api/admin/llm/provider?page_models=true",
  adminLlmProvidersWithImageModels:
    "/api/admin/llm/provider?include_image_gen=true",
  adminLlmProvider: (providerId: number) =>
    `/api/admin/llm/provider/${providerId}`,
  llmRouterModels: "/api/admin/llm/router-models",
  customProviderNames: "/api/admin/llm/custom-provider-names",
  catalogCapabilities: (providerType: string, modelNames: string[]) =>
    `/api/admin/llm/catalog-capabilities?${new URLSearchParams([
      ["provider_type", providerType],
      ...modelNames.map((name): [string, string] => ["model_names", name]),
    ]).toString()}`,
  wellKnownLlmProviders: "/api/admin/llm/built-in/options",
  wellKnownLlmProvider: (providerEndpoint: string) =>
    `/api/admin/llm/built-in/options/${providerEndpoint}`,
  userUsage: "/api/user/usage",
  costOverrides: "/api/admin/cost-overrides",
  adminUsageExport: "/api/admin/usage/export",
  adminSystemUsage: "/api/admin/usage/system",
  adminUsageReset: "/api/admin/usage/reset",

  // ── Image Generation ──────────────────────────────────────────────────────
  imageGenLlmProviders: "/api/admin/image-generation/llm-providers",
  imageGenCatalog: (provider: string) =>
    `/api/admin/image-generation/catalog/${encodeURIComponent(provider)}`,

  documentSets: "/api/manage/document-set",
  documentSetsEditable: "/api/manage/document-set?get_editable=true",
  tags: "/api/query/valid-tags",
  hierarchyNode: (nodeId: number) => `/api/hierarchy-nodes/${nodeId}`,
  connectorStatus: "/api/manage/connector-status",

  adminCredentials: "/api/manage/admin/credential",
  indexingStatus: "/api/manage/admin/connector/indexing-status",
  adminConnectorStatus: "/api/manage/admin/connector/status",
  federatedConnectors: "/api/federated",
  playgroundCaps: "/api/manage/admin/playground-caps",
  connectorGroupRestrictions: "/api/manage/connector-group-restrictions",
  connectorCheckSession: (source: string) => [
    "connector-check-session",
    source,
  ],
  connectorDraftCredential: (source: string) => [
    "connector-draft-credential",
    source,
  ],
  // The checks a run would hold for an unsaved connector form (a POST).
  connectorCheckPlan: (
    source: string,
    accessType: string | null,
    form: string
  ) => ["connector-check-plan", source, accessType, form],
  connectorCheckRun: (runId: string) =>
    `/api/manage/admin/connector-checks/runs/${runId}`,

  googleConnectorCredentials: (service: "gmail" | "google-drive") =>
    `/api/manage/admin/connector/${service}/credentials`,
  googleConnectorPublicCredential: (service: "gmail" | "google-drive") =>
    `/api/manage/admin/connector/${service}/public-credential`,
  googleConnectorServiceAccountCredential: (
    service: "gmail" | "google-drive"
  ) => `/api/manage/admin/connector/${service}/service-account-credential`,

  currentSearchSettings: "/api/search-settings/get-current-search-settings",
  secondarySearchSettings: "/api/search-settings/get-secondary-search-settings",
  reindexProgress: "/api/search-settings/reindex-progress",
  vectorQuantizationSupport: "/api/search-settings/vector-quantization-support",
  reindexErrors: "/api/search-settings/reindex-errors",
  embeddingProviders: "/api/admin/embedding/embedding-provider",

  devIntegrations: "/api/chat/dev/integrations",
  devWorkspace: "/api/chat/dev/workspace",
  chatSessions: "/api/chat/get-user-chat-sessions",
  chatSearch: "/api/chat/search",

  userProjects: "/api/user/projects",
  recentFiles: "/api/user/files/recent",
  userPats: "/api/user/pats",
  userSignInMethods: "/api/user/sign-in-methods",
  oauthProviderGrants: "/api/oauth-provider/grants",
  oauthProviderConsent: (requestId: string): string =>
    `/api/oauth-provider/consent?request=${encodeURIComponent(requestId)}`,
  userPatScopes: "/api/user/pats/scopes",
  notifications: "/api/notifications",
  notificationsSummary: "/api/notifications/summary",
  notificationsPage: (pageNum: number, pageSize: number) => {
    const params = new URLSearchParams({
      page_num: pageNum.toString(),
      page_size: pageSize.toString(),
    });
    return `/api/notifications?${params.toString()}`;
  },
  notificationsBySeverity: (minSeverity: string, pageSize: number) => {
    const params = new URLSearchParams({
      min_severity: minSeverity,
      page_size: pageSize.toString(),
    });
    return `/api/notifications?${params.toString()}`;
  },

  acceptedUsers: "/api/manage/users/accepted/all",
  invitedUsers: "/api/manage/users/invited",
  // Curator-accessible listing of all users (and optionally service-account
  // entries when `?include_api_keys=true`). Used by group create/edit pages so
  // global curators — who cannot hit the admin-only `/accepted/all` and
  // `/invited` endpoints — can still load the member picker.
  groupMemberCandidates: "/api/manage/users?include_api_keys=true",
  pendingTenantUsers: "/api/tenants/users/pending",
  userCounts: "/api/manage/users/counts",

  adminApiKeys: "/api/admin/api-key",

  adminUserGroups: "/api/manage/admin/user-group",
  adminUserGroupsWithDefault:
    "/api/manage/admin/user-group?include_default=true",
  adminUserGroupSummaries: "/api/manage/admin/user-group/summary",
  adminUserGroupSummariesWithDefault:
    "/api/manage/admin/user-group/summary?include_default=true",
  shareableGroups: "/api/manage/user-groups/minimal",
  shareableGroupsManageableFor: (permission: string) =>
    `/api/manage/user-groups/minimal?manageable_for=${encodeURIComponent(permission)}`,
  shareableUsers: (includeApiKeys: boolean, manageableFor?: string) =>
    manageableFor
      ? `/api/users?include_api_keys=${includeApiKeys}&manageable_for=${encodeURIComponent(manageableFor)}`
      : `/api/users?include_api_keys=${includeApiKeys}`,
  userGroupPermissions: (groupId: number) =>
    `/api/manage/admin/user-group/${groupId}/permissions`,
  permissionRegistry: "/api/manage/admin/permissions/registry",
  scimToken: "/api/admin/enterprise-settings/scim/token",

  agentIntegrationCatalog: "/api/integrations/agent-catalog",
  adminIntegrations: "/api/admin/integrations",
  adminRequestedIntegrations: "/api/admin/integrations/requested",
  integrationCatalog: "/api/integrations/catalog",
  catalogSignInScopes: (catalogKey: string, productKeys: readonly string[]) =>
    `/api/integrations/catalog/${catalogKey}/scopes?${new URLSearchParams(
      productKeys.map((productKey) => ["products", productKey])
    )}`,
  adminIntegration: (integrationId: number) =>
    `/api/admin/integrations/${integrationId}`,
  adminIntegrationActions: (integrationId: number) =>
    `/api/admin/integrations/${integrationId}/actions`,
  adminIntegrationAvailability: (integrationId: number) =>
    `/api/admin/integrations/${integrationId}/availability`,
  adminIntegrationServerUrls: (integrationId: number) =>
    `/api/admin/integrations/${integrationId}/server-urls`,
  integrations: "/api/integrations",
  integration: (integrationId: number) => `/api/integrations/${integrationId}`,
  integrationConfiguration: (integrationId: number) =>
    `/api/integrations/${integrationId}/configuration`,
  agentIntegrationIds: (agentId: number) =>
    `/api/integrations/agents/${agentId}`,
  integrationActionPolicies: (integrationId: number) =>
    `/api/action-policies/integration/${integrationId}`,

  userSkills: "/api/plugins",
  chatSkills: "/api/plugins/chat-skills",
  userPlaceholderValues: "/api/user/placeholder-values",
  userSkill: (skillId: string) => `/api/plugins/${skillId}`,
  userSkillPreview: (skillId: string, path?: string) =>
    `/api/plugins/${skillId}/preview${path ? `?path=${encodeURIComponent(path)}` : ""}`,
  userSkillFile: (skillId: string, path: string) =>
    `/api/plugins/${skillId}/file?path=${encodeURIComponent(path)}`,
  pluginSharing: (pluginId: string) => `/api/plugins/${pluginId}/share`,
  editablePlugin: (pluginId: string) => `/api/plugins/${pluginId}/edit`,
  pluginReviewRequests: "/api/plugins/review-requests",
  skillLimitUsers: "/api/plugins/users-over-limit",
  organizationLibraryDefaultAccess:
    "/api/plugins/organization-library/default-access",
  pluginVersions: (pluginId: string) => `/api/plugins/${pluginId}/versions`,
  pluginVersion: (pluginId: string, versionId: string) =>
    `/api/plugins/${pluginId}/versions/${versionId}`,
  /** The files a version changes from `baseVersionId`, or from the published
   * version when that is null. */
  pluginVersionChanges: (
    pluginId: string,
    versionId: string,
    baseVersionId: string | null = null
  ) =>
    `/api/plugins/${pluginId}/versions/${versionId}/changes${
      baseVersionId === null ? "" : `?base_version_id=${baseVersionId}`
    }`,
  pluginUsage: "/api/plugins/usage",
  pluginActivity: (pluginId: string) => `/api/plugins/${pluginId}/activity`,
  agentStats: (agentId: number, start: Date, end: Date) =>
    `/api/analytics/assistant/${agentId}/stats?${new URLSearchParams({
      start: start.toISOString(),
      end: end.toISOString(),
    })}`,
  pluginVersionFile: (pluginId: string, versionId: string, path: string) =>
    `/api/plugins/${pluginId}/versions/${versionId}/file?path=${encodeURIComponent(path)}`,
  marketplaces: "/api/marketplaces",
  marketplace: (marketplaceId: string) => `/api/marketplaces/${marketplaceId}`,

  tools: "/api/tool",
  adminOAuthTestClaims: "/api/admin/oauth-test/claims",

  // ── Voice ─────────────────────────────────────────────────────────────────
  /** The voices a saved provider offers for text to speech. */
  adminLlmProviderVoices: (providerId: number) =>
    `/api/admin/llm/provider/${providerId}/voices`,
  /** The voices a provider type offers, for a provider not saved yet. */
  adminLlmVoicesByType: (providerType: string) =>
    `/api/admin/llm/voices?provider_type=${encodeURIComponent(providerType)}`,
  voiceStatus: "/api/voice/status",

  // ── Spending Limits ───────────────────────────────────────────────────────
  spendingLimits: "/api/admin/spending-limits",
  groupSpendingLimits: (groupId: number) =>
    `/api/admin/spending-limits/groups/${groupId}`,

  usageReport: "/api/admin/usage-report",
  usageReportJobs: "/api/admin/usage-report-jobs",

  webSearchContentProviders: "/api/admin/web-search/content-providers",
  webSearchSearchProviders: "/api/admin/web-search/search-providers",

  tracingProviders: "/api/admin/tracing/providers",

  adminBanner: "/api/admin/banner",

  license: "/api/license",
  billingInformationCloud: "/api/tenants/billing-information",
  billingInformationSelfHosted: "/api/admin/billing/billing-information",

  hooks: "/api/admin/hooks",
  hookSpecs: "/api/admin/hooks/specs",
  logExportStatus: (exportId: string) => `/api/admin/log-export/${exportId}`,

  slackChannels: "/api/manage/admin/slack-app/channel",
  slackBots: "/api/manage/admin/slack-app/bots",
  slackBot: (botId: number) => `/api/manage/admin/slack-app/bots/${botId}`,
  slackBotConfig: (botId: number) =>
    `/api/manage/admin/slack-app/bots/${botId}/config`,

  standardAnswerCategories: "/api/manage/admin/standard-answer/category",
  standardAnswers: "/api/manage/admin/standard-answer",

  adminChatSessionHistory: "/api/admin/chat-session-history",
  adminChatSession: (id: string) => `/api/admin/chat-session-history/${id}`,

  unstructuredApiKeySet: "/api/search-settings/unstructured-api-key-set",

  connector: "/api/manage/connector",
  connectorOAuthDetails: (source: string) =>
    `/api/connector/oauth/details/${source}`,
  // Credentials of one source the caller may attach.
  similarCredentials: (source: string) =>
    `/api/manage/admin/similar-credentials/${source}`,
  credentialCheckReports: (source: string) =>
    `/api/manage/admin/credential/capability-reports?source=${source}`,
  microsoftRateBudgets: (credentialId: number, connectorId: number | null) =>
    `/api/manage/admin/credential/${credentialId}/microsoft-rate-budgets${
      connectorId === null ? "" : `?exclude_connector_id=${connectorId}`
    }`,
  connectorFilesPrefix: (connectorId: number) =>
    `/api/manage/admin/connector/${connectorId}/files?`,
  connectorFiles: (connectorId: number, pageNum: number, pageSize: number) =>
    `${SWR_KEYS.connectorFilesPrefix(connectorId)}page_num=${pageNum}&page_size=${pageSize}`,

  ccPair: (ccPairId: string | number) =>
    `/api/manage/admin/cc-pair/${ccPairId}`,

  ccPairLatestIndexAttempt: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/index-attempts?page_num=0&page_size=1`,
  ccPairDocumentTypes: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/document-types`,
  ccPairRunsPrefix: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/runs?`,
  ccPairRuns: (ccPairId: number, query: CCPairRunsQuery) =>
    `${SWR_KEYS.ccPairRunsPrefix(ccPairId)}${runsQueryParams(query)}`,
  ccPairResolvableRunsCountPrefix: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/runs/resolvable-count?`,
  ccPairResolvableRunsCount: (
    ccPairId: number,
    level: CCPairRunLevel | null,
    q: string,
    since: string | null,
    until: string | null,
    statusGroups: readonly CCPairRunStatusGroup[] | null
  ) =>
    `${SWR_KEYS.ccPairResolvableRunsCountPrefix(ccPairId)}${resolvableCountParams(level, q, since, until, statusGroups)}`,
  ccPairThroughput: (
    ccPairId: number,
    window: CCPairThroughputWindow,
    bins: number,
    tzOffsetMinutes: number
  ) =>
    `/api/manage/admin/cc-pair/${ccPairId}/throughput?${throughputParams(window, bins, tzOffsetMinutes)}`,

  indexMonitoringOverview: (
    window: CCPairThroughputWindow,
    bins: number,
    tzOffsetMinutes: number
  ) =>
    `/api/manage/admin/index-monitoring/overview?${throughputParams(window, bins, tzOffsetMinutes)}`,
  indexMonitoringConnectorsPrefix:
    "/api/manage/admin/index-monitoring/connectors?",
  indexMonitoringConnectors: (query: IndexingConnectorsQuery) => {
    const params = new URLSearchParams({
      page_num: String(query.pageNum),
      page_size: String(query.pageSize),
    });
    if (query.q) params.set("q", query.q);
    for (const bucket of query.status ?? []) params.append("status", bucket);
    return `${SWR_KEYS.indexMonitoringConnectorsPrefix}${params.toString()}`;
  },
  indexMonitoringRunsPrefix: "/api/manage/admin/index-monitoring/runs?",
  indexMonitoringResolvableRunsCountPrefix:
    "/api/manage/admin/index-monitoring/runs/resolvable-count?",
  indexMonitoringResolvableRunsCount: (
    level: CCPairRunLevel | null,
    q: string,
    since: string | null,
    until: string | null,
    statusGroups: readonly CCPairRunStatusGroup[] | null,
    ccPairIds: readonly number[]
  ) =>
    `${SWR_KEYS.indexMonitoringResolvableRunsCountPrefix}${resolvableCountParams(level, q, since, until, statusGroups, ccPairIds)}`,
  indexMonitoringRuns: (query: CCPairRunsQuery, ccPairIds: readonly number[]) =>
    `${SWR_KEYS.indexMonitoringRunsPrefix}${runsQueryParams(query, ccPairIds)}`,
  // Sums the totals of these runs feed URLs. `mutate` matches it by its first element.
  activityRunsCountTag: ACTIVITY_RUNS_COUNT_TAG,
  activityRunsCount: (urls: readonly string[]) =>
    [ACTIVITY_RUNS_COUNT_TAG, ...urls] as const,
  indexAttemptStageMetrics: (indexAttemptId: number) =>
    `/api/manage/admin/index-attempt/${indexAttemptId}/stage-metrics`,

  ccPairHierarchyBreakdown: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/hierarchy-breakdown`,
  ccPairDataAccess: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/data-access`,
  ccPairManageAccess: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/manage-access`,

  ccPairIndexingErrors: (ccPairId: number) =>
    `/api/manage/admin/cc-pair/${ccPairId}/errors`,
  // One attempt's errors grouped open, resolved without retry, then closed, newest first in each, searched by message, document id or entity id.
  ccPairAttemptErrors: (
    ccPairId: number,
    query: {
      indexAttemptId: number;
      q: string;
      pageNum: number;
      pageSize: number;
    }
  ) => {
    const params = new URLSearchParams({
      index_attempt_id: String(query.indexAttemptId),
      page_num: String(query.pageNum),
      page_size: String(query.pageSize),
      include_resolved: "true",
      order: "state",
    });
    if (query.q) params.set("q", query.q);
    return `/api/manage/admin/cc-pair/${ccPairId}/errors?${params.toString()}`;
  },
  // One group sync's failed users or groups, in the same state order as `ccPairAttemptErrors`.
  ccPairSyncErrors: (
    ccPairId: number,
    query: {
      attemptId: number;
      entityKind: SyncEntityKind;
      q: string;
      pageNum: number;
      pageSize: number;
    }
  ) => {
    const params = new URLSearchParams({
      attempt_id: String(query.attemptId),
      entity_kind: query.entityKind,
      page_num: String(query.pageNum),
      page_size: String(query.pageSize),
      include_resolved: "true",
      order: "state",
    });
    if (query.q) params.set("q", query.q);
    return `/api/manage/admin/cc-pair/${ccPairId}/sync-errors?${params.toString()}`;
  },

  // ── Scheduled Tasks ───────────────────────────────────────────────────────
  // `chatScheduledTaskRuns` is a base URL: the run-history table appends
  // `?limit=…` / `?cursor=…`. Invalidate it with a prefix predicate.
  chatScheduledTasks: "/api/scheduled-tasks",
  chatScheduledTasksUnviewedCount: "/api/scheduled-tasks/unviewed-count",
  chatScheduledTaskCatalog: "/api/scheduled-tasks/action-policies",
  chatScheduledTask: (taskId: string) => `/api/scheduled-tasks/${taskId}`,
  chatScheduledTaskActionPolicies: (taskId: string) =>
    `/api/scheduled-tasks/${taskId}/action-policies`,
  chatScheduledTaskRuns: (taskId: string) =>
    `/api/scheduled-tasks/${taskId}/runs`,
  chatScheduledTaskRunsPage: (
    taskId: string,
    limit: number,
    cursor: string | null = null
  ) =>
    `/api/scheduled-tasks/${taskId}/runs?limit=${limit}` +
    (cursor ? `&cursor=${encodeURIComponent(cursor)}` : ""),
  chatScheduledTaskHasUnviewedRuns: (taskId: string) =>
    `/api/scheduled-tasks/${taskId}/runs?limit=1&unviewed=true`,
  chatScheduledRun: (chatSessionId: string) =>
    `/api/scheduled-tasks/chat-sessions/${chatSessionId}/run`,
} as const;

/** A key of any agent list: the member list and both admin lists. */
export function isAgentListKey(key: string): boolean {
  return (
    key.startsWith(SWR_KEYS.agents) ||
    key.startsWith(SWR_KEYS.adminPersona) ||
    key.startsWith(SWR_KEYS.adminAgents)
  );
}
