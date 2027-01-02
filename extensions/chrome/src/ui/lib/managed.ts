import { useEffect, useState } from "react";
import { CHROME_SPECIFIC_STORAGE_KEYS } from "../../utils/constants.js";
import { getManagedSettings } from "../../utils/storage.js";

export interface Managed {
  /** The domain set by policy, or null when the user sets it. */
  domain: string | null;
  /** The new tab choice set by policy, or null when the user sets it. */
  newTab: boolean | null;
}

const NONE: Managed = { domain: null, newTab: null };

async function readManaged(): Promise<Managed> {
  const managed: Record<string, unknown> = await getManagedSettings();
  const domain = managed[CHROME_SPECIFIC_STORAGE_KEYS.ONYX_DOMAIN];
  const newTab = managed[CHROME_SPECIFIC_STORAGE_KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB];
  return {
    domain: typeof domain === "string" ? domain : null,
    newTab: typeof newTab === "boolean" ? newTab : null,
  };
}

/** Settings that the organization's policy sets, kept current. Null until read. */
export function useManaged(): Managed | null {
  const [managed, setManaged] = useState<Managed | null>(null);
  useEffect(() => {
    const load = () => void readManaged().then(setManaged, () => setManaged(NONE));
    load();
    const onChange = (_: unknown, area: string) => {
      if (area === "managed") load();
    };
    chrome.storage.onChanged.addListener(onChange);
    return () => chrome.storage.onChanged.removeListener(onChange);
  }, []);
  return managed;
}
