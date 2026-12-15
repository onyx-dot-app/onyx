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

export const SIGN_IN_METHODS: Record<
  IntegrationShape,
  readonly IntegrationAuthMethod[]
> = {
  mcp_server: ["oauth2", "client_credentials", "api_key", "onyx_login"],
  openapi: ["oauth2", "api_key", "onyx_login"],
  graphql: ["oauth2", "api_key", "onyx_login"],
};

/** The method uses the client fields: a manual OAuth client, or client
 * credentials, which have no authorization URL. */
export function usesClientFields(draft: SignInDraft): boolean {
  return (
    draft.authMethod === "client_credentials" ||
    (draft.authMethod === "oauth2" && draft.providerMode === "manual")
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
};

export interface HeaderDraft {
  name: string;
  value: string;
}

export interface SignInDraft {
  authMode: IntegrationAuthMode;
  authMethod: IntegrationAuthMethod | null;
  /** The header template, one row for each header, in the order shown. */
  headers: HeaderDraft[];
  providerMode: IntegrationOAuthProviderMode;
  authorizationUrl: string;
  tokenUrl: string;
  scopes: string;
  clientId: string;
  clientSecret: string;
  hasClientSecret: boolean;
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
  providerMode: "manual",
  authorizationUrl: "",
  tokenUrl: "",
  scopes: "",
  clientId: "",
  clientSecret: "",
  hasClientSecret: false,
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
  if (draft.authMethod === "oauth2" && draft.providerMode === "manual") {
    if (!isHttpsUrl(draft.authorizationUrl)) errors.push("authorizationUrl");
  }
  if (usesClientFields(draft)) {
    if (!isHttpsUrl(draft.tokenUrl)) errors.push("tokenUrl");
    if (!draft.clientId.trim()) errors.push("clientId");
  }
  // Onyx signs in with the secret, so it is required.
  if (
    draft.authMethod === "client_credentials" &&
    !draft.clientSecret &&
    !draft.hasClientSecret
  )
    errors.push("clientSecret");
  return errors;
}

export function signInPayload(draft: SignInDraft): SignInPayload {
  const method = draft.authMode === "none" ? null : draft.authMethod;
  const oauthClient: OAuthClientInput | null =
    method === "oauth2" || method === "client_credentials"
      ? {
          provider_mode:
            method === "client_credentials" ? "manual" : draft.providerMode,
          authorization_url:
            method === "client_credentials"
              ? ""
              : draft.authorizationUrl.trim(),
          token_url: draft.tokenUrl.trim(),
          scopes: draft.scopes.trim()
            ? draft.scopes.split(/[\s,]+/).filter(Boolean)
            : null,
          additional_params: draft.additionalParams,
          pkce: draft.pkce,
          // A client without the client fields follows the server's metadata.
          token_endpoint_auth_method: usesClientFields(draft)
            ? draft.tokenEndpointAuthMethod
            : null,
          client_id: draft.clientId.trim() || null,
          client_secret: draft.clientSecret || null,
        }
      : null;
  return {
    auth_mode: draft.authMode,
    auth_method: method,
    header_template: method === "api_key" ? headerTemplate(draft) : null,
    oauth_client: oauthClient,
  };
}

export function signInDraftFromDetail(
  detail: AdminIntegrationDetail
): SignInDraft {
  const saved = Object.entries(detail.header_template ?? {});
  const client = detail.oauth_client;
  const providerModes = PROVIDER_MODES[detail.shape];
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
    providerMode:
      client &&
      (client.provider_mode === "onyx" ||
        providerModes.some((mode) => mode === client.provider_mode))
        ? client.provider_mode
        : (providerModes[0] ?? DEFAULT_SIGN_IN.providerMode),
    authorizationUrl: client?.authorization_url ?? "",
    tokenUrl: client?.token_url ?? "",
    scopes: client?.scopes?.join(" ") ?? "",
    clientId: client?.client_id ?? "",
    clientSecret: "",
    hasClientSecret: client?.has_client_secret ?? false,
    additionalParams: client?.additional_params ?? null,
    pkce: client?.pkce ?? null,
    tokenEndpointAuthMethod:
      client?.token_endpoint_auth_method ??
      DEFAULT_SIGN_IN.tokenEndpointAuthMethod,
  };
}

/** One organization OAuth account signs in only after Add, so the setup
 * stays pending, and the server refuses Required until it is done. */
export function setupPendingAfterAdd(draft: SignInDraft): boolean {
  return draft.authMode === "shared" && draft.authMethod === "oauth2";
}
