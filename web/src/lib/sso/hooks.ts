import type {
  PasswordLoginHandoffResponse,
  SsoProviderHandoffResponse,
  SsoSignInLocksResponse,
  SsoProviderRedirectUriTemplatesResponse,
} from "@onyx-ai/shared/api";
import useSWR, { useSWRConfig } from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SSOProviderResponse, SSOProviderType } from "@/lib/sso/types";
import { CREATABLE_SSO_PROVIDER_TYPES } from "@/lib/sso/utils";
import { useSettings } from "@/lib/settings/hooks";
import { Tier } from "@/lib/tiers/types";
import { tierAtLeast } from "@/lib/tiers/utils";
import type { SecuritySettings } from "@/lib/types";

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

/**
 * Loads a provider's handoff on request, and keeps it for
 * `useSSOProviderHandoff`. For a decision made in a click handler.
 */
export function useLoadSSOProviderHandoff() {
  const { mutate } = useSWRConfig();
  return async (providerId: number) => {
    const key = SWR_KEYS.adminSsoProviderHandoff(providerId);
    return mutate<SsoProviderHandoffResponse>(
      key,
      errorHandlingFetcher<SsoProviderHandoffResponse>(key),
      { revalidate: false }
    );
  };
}

/**
 * The workspace's email domains in force, from Security & Hardening. Empty
 * while there is no restriction, or before the settings load. Every sign-in
 * must pass this list, and a provider's own list only narrows it.
 */
export function useWorkspaceEmailDomains(): string[] {
  const { data: security } = useSWR<
    Pick<SecuritySettings, "valid_email_domains">
  >(SWR_KEYS.adminSecuritySettings, errorHandlingFetcher);
  return security?.valid_email_domains ?? [];
}

/** Who signs in with a password, for the warning before it goes off. */
export function usePasswordLoginHandoff(enabled: boolean) {
  return useSWR<PasswordLoginHandoffResponse>(
    enabled ? SWR_KEYS.adminSecurityPasswordLoginHandoff : null,
    errorHandlingFetcher
  );
}

/**
 * Loads the password login handoff on request, and keeps it for
 * `usePasswordLoginHandoff`. For a decision made in a click handler.
 */
export function useLoadPasswordLoginHandoff() {
  const { mutate } = useSWRConfig();
  return async () => {
    const key = SWR_KEYS.adminSecurityPasswordLoginHandoff;
    return mutate<PasswordLoginHandoffResponse>(
      key,
      errorHandlingFetcher<PasswordLoginHandoffResponse>(key),
      { revalidate: false }
    );
  };
}

/**
 * The switches that the backend refuses to turn off, because no admin could
 * sign in afterwards. Refresh it after a change to a provider's enabled
 * state or to password login.
 */
export function useSSOSignInLocks() {
  return useSWR<SsoSignInLocksResponse>(
    SWR_KEYS.adminSsoSignInLocks,
    errorHandlingFetcher
  );
}

/** Why the backend refuses to flip a provider's enabled switch. */
export type SSOProviderLock =
  | "lastSignIn"
  | "selfLockout"
  | "adminLockout"
  | "tier";

/**
 * The backend's rule for one provider's enabled switch, so the switch can show
 * as disabled before a click. `null` when the switch is free. Mirrors
 * `_reject_disabling_last_sign_in`, `_reject_stranding_yourself`,
 * `_reject_stranding_every_admin` and
 * `_require_enterprise_tier_for_additional_enabled_provider` in
 * backend/onyx/server/manage/sso/api.py. Nothing is locked until the data
 * loads; the backend still checks each request.
 */
export function useSSOProviderEnabledLock(
  provider: SSOProviderResponse
): SSOProviderLock | null {
  const settings = useSettings();
  const { data: providers } = useSSOProviders();
  const { data: security } = useSWR<
    Pick<SecuritySettings, "password_auth_enabled">
  >(SWR_KEYS.adminSecuritySettings, errorHandlingFetcher);

  const { data: signInLocks } = useSSOSignInLocks();

  const otherEnabled = Boolean(
    providers?.some((other) => other.id !== provider.id && other.enabled)
  );
  // With password login off, the last enabled provider is the only way in.
  const lastSignIn =
    provider.enabled &&
    providers !== undefined &&
    security?.password_auth_enabled === false &&
    !otherEnabled;
  // Below Enterprise, one provider can be enabled.
  const tierBlocksEnable =
    !provider.enabled &&
    otherEnabled &&
    !tierAtLeast(settings?.tier, Tier.ENTERPRISE);

  // No admin could sign in with this provider off.
  const adminLockout =
    provider.enabled &&
    Boolean(signInLocks?.admin_lockout_provider_ids.includes(provider.id));

  // The admin on this page could not sign in with this provider off.
  const selfLockout =
    provider.enabled &&
    Boolean(signInLocks?.self_lockout_provider_ids.includes(provider.id));

  if (lastSignIn) return "lastSignIn";
  if (selfLockout) return "selfLockout";
  if (adminLockout) return "adminLockout";
  return tierBlocksEnable ? "tier" : null;
}
