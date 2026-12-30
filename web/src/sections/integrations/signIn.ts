import type {
  AdminIntegrationDetail,
  IntegrationAuthMethod,
  IntegrationAuthMode,
  DetectedSignIn,
  IntegrationCreate,
  IntegrationShape,
  OAuthClientInput,
  IntegrationOAuthProviderMode,
  OAuthTokenEndpointAuthMethod,
} from "@/lib/integrations/types";
import { FetchError } from "@/lib/fetcher";
import { ownClientRequired } from "@/lib/integrations/utils";
import { streamMCPServerProbe } from "@/lib/mcp/svc";
import type { MCPSetupProbeResult } from "@/lib/mcp/types";

export const SIGN_IN_METHODS: Record<
  IntegrationShape,
  readonly IntegrationAuthMethod[]
> = {
  mcp_server: ["oauth2", "client_credentials", "api_key", "onyx_login"],
  openapi: ["oauth2", "api_key", "onyx_login"],
  graphql: ["oauth2", "api_key", "onyx_login"],
  index_only: ["oauth2"],
};

/** The method uses the client fields: a manual OAuth client, or client
 * credentials, which have no authorization URL. */
export function usesClientFields(draft: SignInDraft): boolean {
  return (
    draft.authMethod === "client_credentials" ||
    (draft.authMethod === "oauth2" && draft.client === "manual")
  );
}

/** The modes that an admin picks from. Onyx's own client is the choice of
 * a catalog integration, not of this list. */
export const PROVIDER_MODES: Record<
  IntegrationShape,
  readonly Exclude<IntegrationOAuthProviderMode, "onyx">[]
> = {
  mcp_server: ["manual", "discovery"],
  openapi: ["manual"],
  graphql: ["manual"],
  index_only: ["manual"],
};

/** What the admin picks, level by level: the method, whose account Onyx
 * uses, and the OAuth client. */
export type SignInMethod = "none" | "api_key" | "oauth" | "onyx_login";
/** `machine` is OAuth client credentials: Onyx signs in by itself. */
export type SignInAccount = "shared" | "individual" | "machine";
/** `discovery` is a client that Onyx registers at the server. `own` is a
 * client that the admin enters, at the endpoints that the server publishes:
 * both are the `discovery` provider mode on the wire. */
export type SignInClient = IntegrationOAuthProviderMode | "own";
export interface SignInIntent {
  method: SignInMethod;
  account: SignInAccount | null;
  client: SignInClient | null;
}

export interface HeaderDraft {
  name: string;
  value: string;
}

export interface SignInDraft {
  authMode: IntegrationAuthMode;
  authMethod: IntegrationAuthMethod | null;
  /** The header template, one row for each header, in the order shown. */
  headers: HeaderDraft[];
  /** The OAuth client of an OAuth sign-in. Machine to machine keeps it, so a
   * switch back finds the client choice. */
  client: SignInClient;
  authorizationUrl: string;
  tokenUrl: string;
  scopes: string;
  clientId: string;
  clientSecret: string;
  /** The stored secret as the server shows it, masked. The server keeps the
   * stored secret when a save sends the masked value. */
  storedClientSecret: string | null;
  additionalParams: Record<string, string> | null;
  pkce: boolean | null;
  tokenEndpointAuthMethod: OAuthTokenEndpointAuthMethod;
}

/** Each sign-in field, so a save replaces all of the stored ones. */
export type SignInPayload = Required<
  Pick<
    IntegrationCreate,
    "auth_mode" | "auth_method" | "header_template" | "oauth_client"
  >
>;

export type SignInError =
  | "headerName"
  | "headerDuplicate"
  | "headerValue"
  | "authorizationUrl"
  | "tokenUrl"
  | "clientId"
  | "clientSecret";

export const DEFAULT_SIGN_IN: SignInDraft = {
  authMode: "none",
  authMethod: null,
  headers: [{ name: "Authorization", value: "Bearer {api_key}" }],
  client: "manual",
  authorizationUrl: "",
  tokenUrl: "",
  scopes: "",
  clientId: "",
  clientSecret: "",
  storedClientSecret: null,
  additionalParams: null,
  pkce: null,
  tokenEndpointAuthMethod: "client_secret_post",
};

export function signInDraftFromDetected(s: DetectedSignIn): SignInDraft {
  const headers = Object.entries(s.header_template ?? {});
  return {
    ...DEFAULT_SIGN_IN,
    // A key is one for everyone; OAuth signs in each user.
    authMode: s.auth_method === "api_key" ? "shared" : "individual",
    authMethod: s.auth_method,
    headers: headers.length
      ? headers.map(([name, value]) => ({ name, value }))
      : DEFAULT_SIGN_IN.headers,
    authorizationUrl: httpsOrBlank(s.authorization_url),
    tokenUrl: httpsOrBlank(s.token_url),
    scopes: s.scopes.join(" "),
  };
}

/** The placeholders of header values that a person fills, in order and
 * without `user_email`. `{{` and `}}` are literal braces, as the server
 * reads them. */
export function headerPlaceholders(values: string[]): string[] {
  return [
    ...new Set(
      values.flatMap((value) =>
        [...value.matchAll(/\{\{|\}\}|\{([^{}]+)\}/g)].flatMap((match) =>
          match[1] && match[1] !== "user_email" ? [match[1]] : []
        )
      )
    ),
  ];
}

function headerTemplate(draft: SignInDraft): Record<string, string> {
  return Object.fromEntries(
    draft.headers.map((header) => [header.name.trim(), header.value])
  );
}

export function normalizedUrl(value: string): string | null {
  try {
    const url = new URL(value.trim());
    return url.protocol === "https:" || url.protocol === "http:"
      ? url.href
      : null;
  } catch {
    return null;
  }
}

/** The server takes only https endpoints for an OAuth client that a person
 * enters. */
export function isHttpsUrl(value: string): boolean {
  return normalizedUrl(value)?.startsWith("https:") ?? false;
}

/** The URL when it is https, else blank. The server rejects an http
 * endpoint for a client that a person enters, so it is not filled in. */
export function httpsOrBlank(value: string | null | undefined): string {
  return value && isHttpsUrl(value) ? value : "";
}

export function signInErrors(draft: SignInDraft): SignInError[] {
  if (draft.authMode === "none") return [];
  const errors: SignInError[] = [];
  if (draft.authMethod === "api_key") {
    const names = draft.headers.map((header) =>
      header.name.trim().toLowerCase()
    );
    if (names.length === 0 || names.some((name) => !name))
      errors.push("headerName");
    else if (new Set(names).size !== names.length)
      errors.push("headerDuplicate");
    if (headerPlaceholders(Object.values(headerTemplate(draft))).length === 0)
      errors.push("headerValue");
  }
  if (draft.authMethod === "oauth2" && draft.client === "manual") {
    if (!isHttpsUrl(draft.authorizationUrl)) errors.push("authorizationUrl");
  }
  if (usesClientFields(draft) && !isHttpsUrl(draft.tokenUrl))
    errors.push("tokenUrl");
  if (
    (usesClientFields(draft) ||
      (draft.authMethod === "oauth2" && draft.client === "own")) &&
    !draft.clientId.trim()
  )
    errors.push("clientId");
  // Onyx signs in with the secret, so it is required.
  if (
    draft.authMethod === "client_credentials" &&
    !draft.clientSecret &&
    !draft.storedClientSecret
  )
    errors.push("clientSecret");
  return errors;
}

export function signInPayload(draft: SignInDraft): SignInPayload {
  const method = draft.authMode === "none" ? null : draft.authMethod;
  const client = method === "client_credentials" ? "manual" : draft.client;
  // Onyx's client and a registered client are the server's. Onyx reads the
  // endpoints of an own client from the server.
  const entered = client === "manual" || client === "own";
  const oauthClient: OAuthClientInput | null =
    method === "oauth2" || method === "client_credentials"
      ? {
          provider_mode: client === "own" ? "discovery" : client,
          authorization_url:
            method === "client_credentials" || client === "own"
              ? ""
              : draft.authorizationUrl.trim(),
          token_url: client === "own" ? "" : draft.tokenUrl.trim(),
          scopes: draft.scopes.trim()
            ? draft.scopes.split(/[\s,]+/).filter(Boolean)
            : null,
          additional_params: draft.additionalParams,
          pkce: draft.pkce,
          // A client without the client fields follows the server's metadata.
          token_endpoint_auth_method: usesClientFields(draft)
            ? draft.tokenEndpointAuthMethod
            : null,
          client_id: entered ? draft.clientId.trim() || null : null,
          client_secret: entered ? draft.clientSecret || null : null,
        }
      : null;
  return {
    auth_mode: draft.authMode,
    auth_method: method,
    header_template: method === "api_key" ? headerTemplate(draft) : null,
    oauth_client: oauthClient,
  };
}

/** The saved sign-in. `entry` is the catalog entry of a catalog sign-in:
 * without Onyx's own client, it signs in with the organization's own. */
export function signInDraftFromDetail(
  detail: AdminIntegrationDetail,
  entry?: Parameters<typeof ownClientRequired>[0]
): SignInDraft {
  const saved = Object.entries(detail.header_template ?? {});
  const client = detail.oauth_client;
  const providerModes = PROVIDER_MODES[detail.shape];
  const mode =
    client &&
    (client.provider_mode === "onyx" ||
      providerModes.some((option) => option === client.provider_mode))
      ? client.provider_mode
      : (providerModes[0] ?? DEFAULT_SIGN_IN.client);
  return {
    authMode: detail.auth_mode,
    authMethod: detail.auth_method,
    // An API key sign-in with no saved template shows an empty header, not
    // the default, so the form shows what the server has.
    headers: saved.length
      ? saved.map(([name, value]) => ({ name, value }))
      : detail.auth_method === "api_key"
        ? [{ name: "", value: "" }]
        : DEFAULT_SIGN_IN.headers,
    // The server shows the client ID only of a client that the admin entered.
    client:
      (entry && ownClientRequired(entry)) ||
      (mode === "discovery" && client?.client_id)
        ? "own"
        : mode,
    authorizationUrl: client?.authorization_url ?? "",
    tokenUrl: client?.token_url ?? "",
    scopes: client?.scopes?.join(" ") ?? "",
    clientId: client?.client_id ?? "",
    clientSecret: client?.client_secret ?? "",
    storedClientSecret: client?.client_secret ?? null,
    additionalParams: client?.additional_params ?? null,
    pkce: client?.pkce ?? null,
    tokenEndpointAuthMethod:
      client?.token_endpoint_auth_method ??
      DEFAULT_SIGN_IN.tokenEndpointAuthMethod,
  };
}

export function intentOf(draft: SignInDraft): SignInIntent {
  if (draft.authMode === "none")
    return { method: "none", account: null, client: null };
  switch (draft.authMethod) {
    case "api_key":
      return { method: "api_key", account: draft.authMode, client: null };
    case "oauth2":
      return { method: "oauth", account: draft.authMode, client: draft.client };
    case "client_credentials":
      return { method: "oauth", account: "machine", client: null };
    case "onyx_login":
      return { method: "onyx_login", account: null, client: null };
    default:
      return { method: "none", account: null, client: null };
  }
}

/** The draft of an intent. Every field that the intent does not set stays as
 * it is in `prev`, so a switch back finds what the admin typed and the client
 * that the admin chose. Endpoints that the admin enters and has left blank
 * start as the ones in `found`, which the server published. */
export function draftOf(
  intent: SignInIntent,
  prev: SignInDraft,
  found?: Pick<SignInDraft, "authorizationUrl" | "tokenUrl">
): SignInDraft {
  switch (intent.method) {
    case "none":
      // The method stays, so a later choice of sign-in starts from it.
      return { ...prev, authMode: "none" };
    case "api_key":
      return {
        ...prev,
        authMode: intent.account === "individual" ? "individual" : "shared",
        authMethod: "api_key",
      };
    case "oauth": {
      const next: SignInDraft =
        intent.account === "machine"
          ? { ...prev, authMode: "shared", authMethod: "client_credentials" }
          : {
              ...prev,
              authMode: intent.account === "shared" ? "shared" : "individual",
              authMethod: "oauth2",
              client: intent.client ?? prev.client,
            };
      return found && usesClientFields(next)
        ? {
            ...next,
            authorizationUrl: next.authorizationUrl || found.authorizationUrl,
            tokenUrl: next.tokenUrl || found.tokenUrl,
          }
        : next;
    }
    case "onyx_login":
      return { ...prev, authMode: "individual", authMethod: "onyx_login" };
  }
}

/** Who must connect again after a change of the server or the sign-in: each
 * user of an own sign-in, or the admin for a working organization account. A
 * client credentials sign-in gets a new token by itself. */
export function reconnectsAfterChange(
  integration: Pick<
    AdminIntegrationDetail,
    "auth_mode" | "auth_method" | "organization_status"
  >,
  own: boolean
): "users" | "organization" | null {
  const keyed =
    integration.auth_method === "oauth2" ||
    integration.auth_method === "api_key";
  if (!keyed) return null;
  if (integration.auth_mode === "individual") return "users";
  return !own &&
    integration.auth_mode === "shared" &&
    integration.organization_status?.state === "connected"
    ? "organization"
    : null;
}

/** One organization OAuth account signs in only after Add, so the setup
 * stays pending, and the server refuses Required until it is done. */
export function setupPendingAfterAdd(draft: SignInDraft): boolean {
  return draft.authMode === "shared" && draft.authMethod === "oauth2";
}

/** A sign-in for a personal integration: one for the organization becomes
 * the creator's own. */
export function personalSignIn(draft: SignInDraft): SignInDraft {
  if (draft.authMode !== "shared") return draft;
  return draft.authMethod === "api_key" || draft.authMethod === "oauth2"
    ? { ...draft, authMode: "individual" }
    : { ...draft, authMode: "none" };
}

/** The credentials that the header template asks for, by placeholder. */
export function keyFieldNames({ headers }: SignInDraft): string[] {
  return headerPlaceholders(headers.map((header) => header.value));
}

/** The answer of an MCP server check. Only an admin can check a server. */
export type McpProbe = MCPSetupProbeResult | { kind: "forbidden" };
/** A probe that reached the server. */
export type ReachedProbe = Exclude<McpProbe, { kind: "unreachable" }>;

/** Checks the MCP server at the URL. Only admins can check a server, so a
 * refused check is not an unreachable server. Throws only when `signal`
 * aborts. */
export async function probeServer(
  url: string,
  signal?: AbortSignal
): Promise<McpProbe> {
  try {
    return await streamMCPServerProbe(url, () => undefined, signal);
  } catch (failure) {
    if (signal?.aborted) throw failure;
    return failure instanceof FetchError && failure.status === 403
      ? { kind: "forbidden" }
      : { kind: "unreachable", reason: "connection_failed" };
  }
}

/** Sign-in from the probe. The method is set even with no sign-in, so a
 * later choice of sign-in starts from a working method. */
export function mcpSignIn(probe: ReachedProbe): SignInDraft {
  switch (probe.kind) {
    case "oauth": {
      const { discovery } = probe;
      // Registration, else an own client at the published endpoints, else
      // every detail by hand.
      const found = discovery.status === "metadata_found";
      return {
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "oauth2",
        client: !found
          ? "manual"
          : discovery.supports_automatic_registration === true
            ? "discovery"
            : "own",
        authorizationUrl: httpsOrBlank(discovery.authorization_endpoint),
        tokenUrl: httpsOrBlank(discovery.token_endpoint),
        tokenEndpointAuthMethod:
          discovery.token_endpoint_auth_method ??
          DEFAULT_SIGN_IN.tokenEndpointAuthMethod,
      };
    }
    case "auth_unknown":
      return { ...DEFAULT_SIGN_IN, authMode: "shared", authMethod: "api_key" };
    default:
      return { ...DEFAULT_SIGN_IN, authMethod: "oauth2", client: "discovery" };
  }
}

/** The method that the probe found. A guess, or a probe that found no
 * answer, marks none. */
export function mcpDetected(probe: McpProbe): SignInMethod | undefined {
  if (probe.kind === "public") return "none";
  if (probe.kind === "oauth" && probe.discovery.status === "metadata_found")
    return "oauth";
  return undefined;
}

/** Why Onyx cannot register its own client at the sign-in server. */
export function mcpRegistrationUnavailable(
  probe: McpProbe
): "unsupported" | "noAnswer" | undefined {
  if (probe.kind !== "oauth") return undefined;
  if (probe.discovery.status !== "metadata_found") return "noAnswer";
  return probe.discovery.supports_automatic_registration === false
    ? "unsupported"
    : undefined;
}
