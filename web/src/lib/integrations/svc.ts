import { fetchErrorWithDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  AdminIntegrationDetail,
  ConnectionTestResult,
  GraphQLConfig,
  IntegrationActionsResponse,
  IntegrationActionsUpdate,
  IntegrationCreate,
  IntegrationAvailabilityUpdate,
  IntegrationOAuthCallbackResult,
  IntegrationStatus,
  IntegrationUpdate,
  MemberActionPolicies,
  EffectivePolicy,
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
  | IntegrationAvailabilityUpdate
  | { enabled: boolean }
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
    throw await fetchErrorWithDetail(res, `Request failed (${res.status})`);
  }
  return res;
}

/** The base URL and endpoint lines of a spec to import. */
export async function importOpenApiSpec(
  body: { openapi_document: string } | { spec_url: string }
): Promise<OpenApiConfigView> {
  const res = await request(`${SWR_KEYS.integrations}/openapi`, "POST", body);
  return res.json();
}

/** The schema of an endpoint that answers introspection, sent with the
 * header template filled from `signIn.fields`, or with no sign-in. */
export async function introspectGraphQL(
  endpointUrl: string,
  signIn?: {
    header_template: Record<string, string>;
    fields: Record<string, string>;
  }
): Promise<GraphQLConfig> {
  const res = await request(`${SWR_KEYS.integrations}/graphql`, "POST", {
    endpoint_url: endpointUrl,
    ...signIn,
  });
  return res.json();
}

/** `own`: the member route, for the user's own private integration. */
export async function createIntegration(
  body: IntegrationCreate,
  own = false
): Promise<AdminIntegrationDetail> {
  const url = own ? SWR_KEYS.integrations : SWR_KEYS.adminIntegrations;
  const res = await request(url, "POST", body);
  return res.json();
}

/** `own`: the member route, for the user's own private integration. */
export async function updateIntegration(
  id: number,
  body: IntegrationUpdate,
  own = false
): Promise<AdminIntegrationDetail> {
  const url = own ? SWR_KEYS.integration(id) : SWR_KEYS.adminIntegration(id);
  const res = await request(url, "PATCH", body);
  return res.json();
}

export async function deleteIntegration(
  id: number,
  own = false
): Promise<void> {
  const url = own
    ? `${SWR_KEYS.integrations}/${id}`
    : SWR_KEYS.adminIntegration(id);
  await request(url, "DELETE");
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

export async function testIntegrationConnection(
  id: number,
  actionId?: number
): Promise<ConnectionTestResult> {
  const query =
    actionId === undefined
      ? ""
      : `?${new URLSearchParams({ action_id: String(actionId) })}`;
  const res = await request(
    `${SWR_KEYS.adminIntegration(id)}/test${query}`,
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

/** Who gets an integration, in one write: the access for everyone
 * (`off`, `available` or `required`), the groups to change and the users
 * that get it. A group left out keeps its setting. */
export async function setIntegrationAvailability(
  id: number,
  body: IntegrationAvailabilityUpdate
): Promise<AdminIntegrationDetail> {
  const res = await request(
    SWR_KEYS.adminIntegrationAvailability(id),
    "PUT",
    body
  );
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

/** Disconnect: the server turns the integration off for the user and
 * deletes the user's own connection. */
export async function deleteUserConnection(
  id: number
): Promise<MemberIntegration> {
  const res = await request(
    `${SWR_KEYS.integrations}/${id}/connection`,
    "DELETE"
  );
  return res.json();
}

/** The query parameters of an OAuth authorization response. */
export interface IntegrationOAuthCallbackParams {
  ticket?: string;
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
  actions: Record<number, PolicyValue | null>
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
