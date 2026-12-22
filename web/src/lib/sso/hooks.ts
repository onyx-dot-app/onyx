import type {
  SsoProviderHandoffResponse,
  SsoProviderRedirectUriTemplatesResponse,
} from "@onyx-ai/shared/api";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SSOProviderResponse, SSOProviderType } from "@/lib/sso/types";
import { CREATABLE_SSO_PROVIDER_TYPES } from "@/lib/sso/utils";

interface SupportedSSOProviderTypes {
  providerTypes: SSOProviderType[];
  isLoading: boolean;
  error?: unknown;
}

// Provider types this deployment can serve, in form display order. Keep the
// picker disabled while loading: an empty list is not yet "none supported".
export function useSupportedSSOProviderTypes(): SupportedSSOProviderTypes {
  const { data, error, isLoading } = useSWR<SSOProviderType[]>(
    SWR_KEYS.adminSsoProviderTypes,
    errorHandlingFetcher
  );

  return {
    // SWR's isLoading is false once the first request settles, error included,
    // so the picker never waits on data that failed to arrive.
    providerTypes: CREATABLE_SSO_PROVIDER_TYPES.filter((type) =>
      (data ?? []).includes(type)
    ),
    isLoading,
    error,
  };
}

/**
 * The redirect URI that a new provider with this type and name gets.
 * `undefined` with no name, and until the templates load. The backend sends
 * one template per type, one time; the name goes into it here, so the URI
 * follows each character with no request.
 */
export function useNewSSOProviderRedirectUri(
  providerType: SSOProviderType,
  name: string
): string | undefined {
  const { data } = useSWR<SsoProviderRedirectUriTemplatesResponse>(
    SWR_KEYS.adminSsoProviderRedirectUriTemplates,
    errorHandlingFetcher
  );
  const trimmed = name.trim();
  const template = data?.templates[providerType];
  if (!trimmed || !data || !template) return undefined;
  return template.replaceAll(data.name_placeholder, trimmed);
}

/** Every SSO provider of the workspace, for the admin page. */
export function useSSOProviders() {
  return useSWR<SSOProviderResponse[]>(
    SWR_KEYS.adminSsoProviders,
    errorHandlingFetcher
  );
}

/**
 * How many users signed in with a provider, for its delete confirmation.
 * Pass `null` to fetch nothing, as while the confirmation is closed.
 */
export function useSSOProviderHandoff(providerId: number | null) {
  return useSWR<SsoProviderHandoffResponse>(
    providerId === null ? null : SWR_KEYS.adminSsoProviderHandoff(providerId),
    errorHandlingFetcher
  );
}
