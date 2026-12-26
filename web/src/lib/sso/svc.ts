import type {
  OAuth2AuthorizeResponse,
  SsoLoginDomainStatus,
} from "@onyx-ai/shared/api";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SSOProviderOption, SSOProviderType } from "@/lib/auth/types";
import { FetchError, parseErrorDetail } from "@/lib/fetcher";
import {
  SSOProviderCreateRequest,
  SSOProviderResponse,
  SSOProviderUpdateRequest,
} from "@/lib/sso/types";

const JSON_HEADERS = { "Content-Type": "application/json" };

/** Every JSON body the SSO endpoints below accept. */
type SSORequestBody =
  | SSOProviderCreateRequest
  | SSOProviderUpdateRequest
  | { email: string }
  | { enabled: boolean }
  | { domains: string[] }
  | { domain: string };

async function ssoRequest<T>(
  url: string,
  method: string,
  body?: SSORequestBody
): Promise<T> {
  const response = await fetch(
    url,
    body === undefined
      ? { method }
      : { method, headers: JSON_HEADERS, body: JSON.stringify(body) }
  );
  if (!response.ok) {
    const detail = await parseErrorDetail(response, "Request failed");
    throw new FetchError(detail, response.status, { detail });
  }
  return response.json();
}

export function createSSOProvider(
  request: SSOProviderCreateRequest
): Promise<SSOProviderResponse> {
  return ssoRequest<SSOProviderResponse>(
    SWR_KEYS.adminSsoProviders,
    "POST",
    request
  );
}

export function updateSSOProvider(
  providerId: number,
  request: SSOProviderUpdateRequest
): Promise<SSOProviderResponse> {
  return ssoRequest<SSOProviderResponse>(
    `${SWR_KEYS.adminSsoProviders}/${providerId}`,
    "PATCH",
    request
  );
}

// The backend serves snake_case, so the wire shape is spelled out separately
// from the camelCase model rather than cast across the boundary.
interface SSOProviderOptionWire {
  name: string;
  display_name: string;
  provider_type: SSOProviderType;
  authorize_url: string;
}

export async function discoverSSOProviders(
  email: string
): Promise<SSOProviderOption[]> {
  const data = await ssoRequest<{ providers?: SSOProviderOptionWire[] }>(
    "/api/auth/sso/discover",
    "POST",
    { email }
  );
  return (data.providers ?? []).map((provider) => ({
    name: provider.name,
    displayName: provider.display_name,
    providerType: provider.provider_type,
    authorizeUrl: provider.authorize_url,
  }));
}

export function setSSOProviderEnabled(
  providerId: number,
  enabled: boolean
): Promise<SSOProviderResponse> {
  return ssoRequest<SSOProviderResponse>(
    `${SWR_KEYS.adminSsoProviders}/${providerId}/enabled`,
    "POST",
    { enabled }
  );
}

export async function deleteSSOProvider(providerId: number): Promise<void> {
  await ssoRequest<null>(
    `${SWR_KEYS.adminSsoProviders}/${providerId}`,
    "DELETE"
  );
}

/**
 * Start a sign-in test. Returns the provider's sign-in URL for the admin's
 * browser to open. The test makes no user, link or session.
 */
export async function startSSOProviderSignInTest(
  providerId: number
): Promise<string> {
  const { authorization_url } = await ssoRequest<OAuth2AuthorizeResponse>(
    `${SWR_KEYS.adminSsoProviders}/${providerId}/sign-in-test`,
    "GET"
  );
  return authorization_url;
}

export interface SSOLoginDomains {
  domains: SsoLoginDomainStatus[];
}

export function fetchDomainRecords(
  domains: string[]
): Promise<SSOLoginDomains> {
  return ssoRequest<SSOLoginDomains>(
    `${SWR_KEYS.adminSsoDomains}/records`,
    "POST",
    { domains }
  );
}

export function verifyDomainViaDns(domain: string): Promise<SSOLoginDomains> {
  return ssoRequest<SSOLoginDomains>(
    `${SWR_KEYS.adminSsoDomains}/verify-dns`,
    "POST",
    { domain }
  );
}
