import { EnterpriseSettings, Settings } from "@/lib/settings/types";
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

export async function fetchEnterpriseSettingsSS(): Promise<EnterpriseSettings | null> {
  try {
    const response = await fetchSS("/enterprise-settings");
    if (!response?.ok) return null;
    return response.json();
  } catch {
    return null;
  }
}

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
