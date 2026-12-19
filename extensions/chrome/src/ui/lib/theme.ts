import { useEffect, useState } from "react";
import { CHROME_SPECIFIC_STORAGE_KEYS } from "../../utils/constants.js";

export type Theme = "light" | "dark";

const KEY = CHROME_SPECIFIC_STORAGE_KEYS.THEME;
const scheme = window.matchMedia("(prefers-color-scheme: dark)");

export function systemTheme(): Theme {
  return scheme.matches ? "dark" : "light";
}

function asTheme(value: unknown): Theme | null {
  return value === "light" || value === "dark" ? value : null;
}

function apply(theme: Theme): void {
  document.documentElement.classList.toggle("dark", theme === "dark");
}

/** The theme the Onyx app last reported, or the system's when there is none. */
export async function readTheme(): Promise<Theme> {
  const stored = await chrome.storage.local.get(KEY);
  return asTheme(stored[KEY]) ?? systemTheme();
}

/** Applies the theme to the page now and whenever it changes. */
export function applyStoredTheme(): void {
  void readTheme().then(apply);
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local" || !(KEY in changes)) return;
    apply(asTheme(changes[KEY]?.newValue) ?? systemTheme());
  });
  // Without a saved theme, the page follows the system.
  scheme.addEventListener("change", () => void readTheme().then(apply));
}

/** The current theme and a setter that saves it for every extension page. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState<Theme>(() =>
    document.documentElement.classList.contains("dark") ? "dark" : "light"
  );
  useEffect(() => {
    void readTheme().then(setTheme);
    const onChange = (changes: Record<string, chrome.storage.StorageChange>, area: string) => {
      if (area === "local" && KEY in changes)
        setTheme(asTheme(changes[KEY]?.newValue) ?? systemTheme());
    };
    const onScheme = () => void readTheme().then(setTheme);
    chrome.storage.onChanged.addListener(onChange);
    scheme.addEventListener("change", onScheme);
    return () => {
      chrome.storage.onChanged.removeListener(onChange);
      scheme.removeEventListener("change", onScheme);
    };
  }, []);
  const save = (next: Theme) => {
    setTheme(next);
    apply(next);
    void chrome.storage.local.set({ [KEY]: next });
  };
  return [theme, save];
}

export function storePreferences(payload?: {
  theme?: unknown;
  followSystem?: boolean;
  backgroundUrl?: string;
}) {
  const theme = asTheme(payload?.theme);
  if (!theme) return;
  const values: Record<string, unknown> = {
    [KEY]: payload?.followSystem === true ? "system" : theme,
  };
  if (payload?.backgroundUrl !== undefined)
    values[CHROME_SPECIFIC_STORAGE_KEYS.BACKGROUND_IMAGE] = payload.backgroundUrl;
  void chrome.storage.local.set(values);
}
