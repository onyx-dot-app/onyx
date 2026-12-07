import { getStoredServerUrl } from "@/state/session";

function normalizePrefix(raw: string): string {
  const trimmed = raw.replace(/^\/+|\/+$/g, "");
  return trimmed ? `/${trimmed}` : "";
}
const API_PREFIX = normalizePrefix(
  process.env.EXPO_PUBLIC_API_PREFIX ?? "/api",
);

export function getApiPrefix(): string {
  return API_PREFIX;
}

export function getBaseUrl(): string {
  const raw = getStoredServerUrl() ?? process.env.EXPO_PUBLIC_API_URL;
  if (!raw) {
    throw new Error(
      "No Onyx server URL configured. Connect to an instance first " +
        "(or set EXPO_PUBLIC_API_URL in mobile/.env.local for development).",
    );
  }
  return `${raw.replace(/\/+$/, "")}${API_PREFIX}`;
}
