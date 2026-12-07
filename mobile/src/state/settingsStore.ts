import { create } from "zustand";

import { appStorage } from "@/state/storage";

const AUTO_SCROLL_ENABLED_KEY = "onyx.settings.auto_scroll_enabled";

function readAutoScrollEnabled(): boolean {
  return appStorage.getBoolean(AUTO_SCROLL_ENABLED_KEY) ?? true;
}

interface SettingsState {
  autoScrollEnabled: boolean;
  setAutoScrollEnabled: (enabled: boolean) => void;
}

export const useSettings = create<SettingsState>((set) => ({
  autoScrollEnabled: readAutoScrollEnabled(),
  setAutoScrollEnabled: (autoScrollEnabled) => {
    appStorage.set(AUTO_SCROLL_ENABLED_KEY, autoScrollEnabled);
    set({ autoScrollEnabled });
  },
}));
