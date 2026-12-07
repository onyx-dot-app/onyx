import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SSOProviderType } from "@/lib/sso/types";
import { CREATABLE_SSO_PROVIDER_TYPES } from "@/lib/sso/utils";

interface SupportedSSOProviderTypes {
  providerTypes: SSOProviderType[];
  isLoading: boolean;
  error?: unknown;
}

export function useSupportedSSOProviderTypes(): SupportedSSOProviderTypes {
  const { data, error, isLoading } = useSWR<SSOProviderType[]>(
    SWR_KEYS.adminSsoProviderTypes,
    errorHandlingFetcher
  );

  return {
    providerTypes: CREATABLE_SSO_PROVIDER_TYPES.filter((type) =>
      (data ?? []).includes(type)
    ),
    isLoading,
    error,
  };
}
