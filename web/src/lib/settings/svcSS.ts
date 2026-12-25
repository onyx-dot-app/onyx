import { headers } from "next/headers";
import { cache } from "react";
import { EnterpriseSettings, Settings } from "@/lib/settings/types";
import { isAuthPath, ORIGINAL_PATH_HEADER } from "@/lib/auth/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { fetchSS } from "@/lib/utilsSS";

export async function fetchStandardSettingsSS(): Promise<Settings | null> {
  try {
    const response = await fetchSS("/settings");
    if (!response?.ok) return null;
    return response.json();
  } catch {
    return null;
  }
}

// One backend call per request: the root layout and its metadata both read it.
// `null`: a CE backend, which has no such route. `undefined`: the call failed.
const readEnterpriseSettingsSS = cache(
  async (): Promise<EnterpriseSettings | null | undefined> => {
    try {
      const response = await fetchSS("/enterprise-settings");
      if (response?.status === 404) return null;
      if (!response?.ok) return undefined;
      const body: Promise<EnterpriseSettings> = response.json();
      return await body;
    } catch {
      return undefined;
    }
  }
);

export async function fetchEnterpriseSettingsSS(): Promise<EnterpriseSettings | null> {
  return (await readEnterpriseSettingsSS()) ?? null;
}

/**
 * SWR fallback data that lets the server render an auth page, and not an empty
 * document. `useSettings` needs only the enterprise settings there, and the
 * root layout reads them for every request, so this makes no call of its own.
 * A failed read gives no data: the browser then asks, and the page stays blank
 * until it has the answer.
 *
 * Other pages get no data. The browser would have to hydrate the whole app,
 * which makes a warm load usable later.
 */
export async function fetchAuthPageFallbackSS(): Promise<
  Record<string, EnterpriseSettings | null>
> {
  const path = (await headers()).get(ORIGINAL_PATH_HEADER)?.split("?")[0] ?? "";
  if (!isAuthPath(path)) return {};
  const enterpriseSettings = await readEnterpriseSettingsSS();
  return enterpriseSettings === undefined
    ? {}
    : { [SWR_KEYS.enterpriseSettings]: enterpriseSettings };
}
