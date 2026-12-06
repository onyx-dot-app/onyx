import { fetchErrorDetail, fetchErrorFrom } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  AdminIntegrationDetail,
  GraphQLConfig,
  InstallationPolicy,
  IntegrationActionsResponse,
  IntegrationActionsUpdate,
  IntegrationCreate,
  IntegrationGroupSettingChange,
  IntegrationOAuthCallbackResult,
  IntegrationStatus,
  IntegrationUpdate,
  IntegrationSharesUpdate,
  IntegrationSharesView,
  MemberActionPolicies,
  PolicyValue,
  OpenApiConfigView,
  MemberIntegration,
  McpCompletion,
  McpCompletionRequest,
  McpPromptRequest,
  McpPromptResult,
  McpResourceRead,
  McpResourceReadRequest,
} from "@/lib/integrations/types";

type RequestBody =
  | IntegrationCreate
  | IntegrationUpdate
  | IntegrationActionsUpdate
  | { fields: Record<string, string> }
  | { organization: boolean; return_path: string }
  | { installation_policy: InstallationPolicy }
  | { group_settings: IntegrationGroupSettingChange[] }
  | { enabled: boolean }
  | IntegrationSharesUpdate
  | { code: string; state: string }
  | { actions: Record<string, "allow" | null> }
  | { openapi_document: string }
  | { spec_url: string }
  | { endpoint_url: string }
  | { url: string }
  | McpResourceReadRequest
  | McpPromptRequest
  | McpCompletionRequest;

async function request(
  url: string,
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  body?: RequestBody
): Promise<Response> {
  const res = await fetch(url, {
    method,
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    const error = await fetchErrorFrom(res, `Request failed (${res.status})`);
    error.message = fetchErrorDetail(error) ?? error.message;
    throw error;
  }
  return res;
}

/** The base URL and endpoint lines of a spec to import. */
export async function importOpenApiSpec(
  body: { openapi_document: string } | { spec_url: string }
): Promise<OpenApiConfigView> {
  const res = await request(
    `${SWR_KEYS.adminIntegrations}/openapi-import`,
    "POST",
    body
  );
  return res.json();
}

/** The schema of an endpoint that answers introspection with no sign-in. */
export async function introspectGraphQL(
  endpointUrl: string
): Promise<GraphQLConfig> {
  const res = await request(
    `${SWR_KEYS.adminIntegrations}/graphql-introspect`,
    "POST",
    { endpoint_url: endpointUrl }
  );
  return res.json();
}

export async function createIntegration(
  body: IntegrationCreate
): Promise<AdminIntegrationDetail> {
  const res = await request(SWR_KEYS.adminIntegrations, "POST", body);
  return res.json();
}

export async function updateIntegration(
  id: number,
  body: IntegrationUpdate
): Promise<AdminIntegrationDetail> {
  const res = await request(SWR_KEYS.adminIntegration(id), "PATCH", body);
  return res.json();
}

export async function deleteIntegration(id: number): Promise<void> {
  await request(SWR_KEYS.adminIntegration(id), "DELETE");
}

export async function updateIntegrationActions(
  id: number,
  body: IntegrationActionsUpdate
): Promise<IntegrationActionsResponse> {
  const res = await request(SWR_KEYS.adminIntegrationActions(id), "PUT", body);
  return res.json();
}

export async function refreshIntegrationActions(
  id: number
): Promise<IntegrationActionsResponse> {
  const res = await request(
    `${SWR_KEYS.adminIntegrationActions(id)}/refresh`,
    "POST"
  );
  return res.json();
}

export async function saveOrganizationConnection(
  id: number,
  fields: Record<string, string>
): Promise<IntegrationStatus> {
  const res = await request(
    `${SWR_KEYS.adminIntegration(id)}/organization-connection`,
    "PUT",
    { fields }
  );
  return res.json();
}

export async function deleteOrganizationConnection(
  id: number
): Promise<IntegrationStatus> {
  const res = await request(
    `${SWR_KEYS.adminIntegration(id)}/organization-connection`,
    "DELETE"
  );
  return res.json();
}

async function startOAuth(
  id: number,
  organization: boolean,
  returnPath: string
): Promise<string> {
  const res = await request(`/api/integrations/${id}/oauth/start`, "POST", {
    organization,
    return_path: returnPath,
  });
  const body: { authorization_url: string } = await res.json();
  return body.authorization_url;
}

/** Sets the company install setting of an integration. */
export async function setIntegrationInstallationPolicy(
  id: number,
  installationPolicy: InstallationPolicy
): Promise<void> {
  await request(SWR_KEYS.adminIntegrationInstallationPolicy(id), "PUT", {
    installation_policy: installationPolicy,
  });
}

/** Set the install setting of some groups. A group left out keeps its
 * setting. */
export async function setIntegrationGroupSettings(
  id: number,
  groupSettings: IntegrationGroupSettingChange[]
): Promise<AdminIntegrationDetail> {
  const res = await request(SWR_KEYS.adminIntegrationGroupSettings(id), "PUT", {
    group_settings: groupSettings,
  });
  return res.json();
}

export function startOrganizationOAuth(
  id: number,
  returnPath: string
): Promise<string> {
  return startOAuth(id, true, returnPath);
}

export function startUserOAuth(
  id: number,
  returnPath: string
): Promise<string> {
  return startOAuth(id, false, returnPath);
}

export async function saveUserConnection(
  id: number,
  fields: Record<string, string>
): Promise<IntegrationStatus> {
  const res = await request(
    `${SWR_KEYS.integrations}/${id}/connection`,
    "PUT",
    {
      fields,
    }
  );
  return res.json();
}

export async function deleteUserConnection(
  id: number
): Promise<IntegrationStatus> {
  const res = await request(
    `${SWR_KEYS.integrations}/${id}/connection`,
    "DELETE"
  );
  return res.json();
}

/** Exchanges the code of an OAuth callback. The code is single-use. */
export async function completeIntegrationOAuth(
  code: string,
  state: string
): Promise<IntegrationOAuthCallbackResult> {
  const res = await request(`${SWR_KEYS.integrations}/oauth/callback`, "POST", {
    code,
    state,
  });
  return res.json();
}

/** Saves the user's "Don't ask me" choices: "allow" saves one, null clears it. */
export async function saveMemberActionPolicies(
  id: number,
  actions: Record<string, PolicyValue | null>
): Promise<MemberActionPolicies> {
  const res = await request(SWR_KEYS.integrationActionPolicies(id), "PUT", {
    actions,
  });
  return res.json();
}

/** The user's on/off switch of an integration. */
export async function setIntegrationEnabled(
  id: number,
  enabled: boolean
): Promise<MemberIntegration> {
  const res = await request(`${SWR_KEYS.integration(id)}/enabled`, "PUT", {
    enabled,
  });
  return res.json();
}

export async function linkIntegrationServerUrl(
  id: number,
  url: string
): Promise<string[]> {
  const res = await request(SWR_KEYS.adminIntegrationServerUrls(id), "PUT", {
    url,
  });
  return res.json();
}

export async function unlinkIntegrationServerUrl(
  id: number,
  url: string
): Promise<string[]> {
  const res = await request(
    `${SWR_KEYS.adminIntegrationServerUrls(id)}?${new URLSearchParams({ url })}`,
    "DELETE"
  );
  return res.json();
}

export async function updateIntegrationShares(
  id: number,
  body: IntegrationSharesUpdate
): Promise<IntegrationSharesView> {
  const res = await request(SWR_KEYS.integrationAccess(id), "PUT", body);
  return res.json();
}

/** Reads an MCP resource with the user's credentials. */
export async function readMcpResource(
  integrationId: number,
  body: McpResourceReadRequest
): Promise<McpResourceRead> {
  const res = await request(
    `${SWR_KEYS.integration(integrationId)}/mcp-context/read`,
    "POST",
    body
  );
  return res.json();
}

/** Gets the messages of an MCP prompt for the user's argument values. */
export async function getMcpPrompt(
  integrationId: number,
  body: McpPromptRequest
): Promise<McpPromptResult> {
  const res = await request(
    `${SWR_KEYS.integration(integrationId)}/mcp-context/prompt`,
    "POST",
    body
  );
  return res.json();
}

/** The server's suggestions for one prompt or template argument. */
export async function completeMcpArgument(
  integrationId: number,
  body: McpCompletionRequest
): Promise<McpCompletion> {
  const res = await request(
    `${SWR_KEYS.integration(integrationId)}/mcp-context/complete`,
    "POST",
    body
  );
  return res.json();
}
