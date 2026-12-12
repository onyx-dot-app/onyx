import type {
  AdminIntegrationDetail,
  IntegrationAuthMethod,
  IntegrationAuthMode,
  IntegrationCreate,
  IntegrationPreset,
  IntegrationShape,
  OAuthClientInput,
  IntegrationOAuthProviderMode,
} from "@/lib/integrations/types";

/** A preset takes its methods from `IntegrationPreset.auth_methods`. */
export const SIGN_IN_METHODS: Record<
  Exclude<IntegrationShape, "preset">,
  readonly IntegrationAuthMethod[]
> = {
  mcp_server: ["oauth2", "client_credentials", "api_key", "onyx_login"],
  openapi: ["oauth2", "api_key", "onyx_login"],
  graphql: ["oauth2", "api_key", "onyx_login"],
  custom: ["api_key"],
};

/** The methods that fit a sign-in mode. Onyx login sends each user's own
 * login, so the server accepts it only with `individual`. Client credentials
 * are one Onyx sign-in, so only with `shared`. */
export function methodsForMode(
  methods: readonly IntegrationAuthMethod[],
  mode: IntegrationAuthMode
): IntegrationAuthMethod[] {
  if (mode === "none") return [];
  const other: IntegrationAuthMethod =
    mode === "individual" ? "client_credentials" : "onyx_login";
  return methods.filter((method) => method !== other);
}

/** The method uses the client fields: a manual OAuth client, or client
 * credentials, which have no authorization URL. */
export function usesClientFields(draft: SignInDraft): boolean {
  return (
    draft.authMethod === "client_credentials" ||
    (draft.authMethod === "oauth2" && draft.providerMode === "manual")
  );
}

export function presetAuthMethods(
  preset: IntegrationPreset
): IntegrationAuthMethod[] {
  return preset.auth_methods.flatMap((method) => (method ? [method] : []));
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
  custom: ["manual"],
  preset: ["preset"],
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
};

/** Without `user_email`. */
function placeholders(headers: Record<string, string>): string[] {
  return [
    ...new Set(
      Object.values(headers).flatMap((value) =>
        [...value.matchAll(/\{([^}]+)\}/g)].flatMap((match) =>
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
    if (placeholders(headerTemplate(draft)).length === 0)
      errors.push("headerValue");
  }
  if (draft.authMethod === "oauth2" && draft.providerMode === "manual") {
    if (!normalizedUrl(draft.authorizationUrl)) errors.push("authorizationUrl");
  }
  if (usesClientFields(draft)) {
    if (!normalizedUrl(draft.tokenUrl)) errors.push("tokenUrl");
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
  };
}
