import { normalizeOnyxDomain } from "../../utils/storage.js";

/** The Onyx domain as the user typed it, cleaned up. */
export function normalizeDomain(value: string): string {
  return String(normalizeOnyxDomain(value));
}

export function isValidDomain(value: string): boolean {
  try {
    new URL(value);
    return true;
  } catch {
    return false;
  }
}
