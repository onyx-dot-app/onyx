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
  | IntegrationOAuthCallbackParams
  | { actions: Record<string, "allow" | null> }
  | { openapi_document: string }
  | { spec_url: string }
  | { endpoint_url: string }
  | { url: string };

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
/** `installationPolicy`: a company setting to save in the same request, so
 * the server checks the two against the stored settings. */
export async function setIntegrationGroupSettings(
  id: number,
  groupSettings: IntegrationGroupSettingChange[],
  installationPolicy?: InstallationPolicy
): Promise<AdminIntegrationDetail> {
  const res = await request(SWR_KEYS.adminIntegrationGroupSettings(id), "PUT", {
    group_settings: groupSettings,
    installation_policy: installationPolicy,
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

/** The query parameters of an OAuth authorization response. */
export interface IntegrationOAuthCallbackParams {
  state: string;
  code: string | null;
  iss: string | null;
  error: string | null;
  error_description: string | null;
}

/** Sends an OAuth callback to the backend. The code is single-use. */
export async function completeIntegrationOAuth(
  params: IntegrationOAuthCallbackParams
): Promise<IntegrationOAuthCallbackResult> {
  const res = await request(
    `${SWR_KEYS.integrations}/oauth/callback`,
    "POST",
    params
  );
  return res.json();
}

/** The newest policy save of each integration, sent or still waiting. */
const policySaves = new Map<number, Promise<MemberActionPolicies | null>>();

/** Saves the user's "Don't ask me" choices: "allow" saves one, null clears it.
 * Each save waits for the integration's previous one, so the server applies
 * choices in the order the user made them. */
export function saveMemberActionPolicies(
  id: number,
  actions: Record<string, PolicyValue | null>
): Promise<MemberActionPolicies> {
  const save = (policySaves.get(id) ?? Promise.resolve(null))
    .catch(() => null)
    .then(async (): Promise<MemberActionPolicies> => {
      const res = await request(SWR_KEYS.integrationActionPolicies(id), "PUT", {
        actions,
      });
      return res.json();
    });
  policySaves.set(id, save);
  return save;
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
