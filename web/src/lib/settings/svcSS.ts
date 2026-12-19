import { cache } from "react";
import { EnterpriseSettings, Settings } from "@/lib/settings/types";
import { type CookieSource, fetchSS } from "@/lib/utilsSS";

export async function fetchStandardSettingsSS(
  cookieSource?: CookieSource
): Promise<Settings | null> {
  try {
    const response = await fetchSS("/settings", undefined, cookieSource);
    if (!response?.ok) return null;
    return response.json();
  } catch {
    return null;
  }
}

// One backend call per request: the root layout and its metadata both read it.
export const fetchEnterpriseSettingsSS = cache(
  async (): Promise<EnterpriseSettings | null> => {
    try {
      const response = await fetchSS("/enterprise-settings");
      if (!response?.ok) return null;
      return response.json();
    } catch {
      return null;
    }
  }
);

async function fetchCustomAnalyticsScriptSS(): Promise<string | null> {
  try {
    const response = await fetchSS(
      "/enterprise-settings/custom-analytics-script"
    );
    if (!response?.ok) return null;
    return response.json();
  } catch {
    return null;
  }
}
