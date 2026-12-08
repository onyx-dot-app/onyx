"use client";

import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useSyncExternalStore,
} from "react";

/**
 * Shared wide chat state: when on, chat messages and the input bar widen from
 * the reading width to the wide width (`--width-chat-wide-max`), centered.
 * Lives in context so the Appearance setting and the chat page stay in sync.
 * Persists per-browser in localStorage; reads false on the server and during
 * hydration so SSR and the first client render agree.
 */
// Browsers store the choice under this key.
const STORAGE_KEY = "onyx:fullWidthChat";

interface WideChatContextValue {
  wideChat: boolean;
  setWideChat: (enabled: boolean) => void;
}

const WideChatContext = createContext<WideChatContextValue | null>(null);

// Notifies on a change from this tab; `storage` covers other tabs.
const listeners = new Set<() => void>();

function subscribe(onChange: () => void): () => void {
  listeners.add(onChange);
  window.addEventListener("storage", onChange);
  return () => {
    listeners.delete(onChange);
    window.removeEventListener("storage", onChange);
  };
}

function readWideChat(): boolean {
  try {
    return localStorage.getItem(STORAGE_KEY) === "true";
  } catch {
    // Storage may be unavailable (e.g. private browsing); keep the default.
    return sessionWideChat;
  }
}

// The choice for this session when storage cannot persist it.
let sessionWideChat = false;

interface WideChatProviderProps {
  children: React.ReactNode;
}

export function WideChatProvider({ children }: WideChatProviderProps) {
  const wideChat = useSyncExternalStore(subscribe, readWideChat, () => false);

  const setWideChat = useCallback((enabled: boolean) => {
    sessionWideChat = enabled;
    try {
      localStorage.setItem(STORAGE_KEY, String(enabled));
    } catch {
      // Persisting is best-effort. The setting still applies for this session.
    }
    listeners.forEach((listener) => listener());
  }, []);

  const value = useMemo(
    () => ({ wideChat, setWideChat }),
    [wideChat, setWideChat]
  );

  return (
    <WideChatContext.Provider value={value}>
      {children}
    </WideChatContext.Provider>
  );
}

export function useWideChat(): WideChatContextValue {
  const ctx = useContext(WideChatContext);
  if (!ctx) {
    throw new Error("useWideChat must be used within a WideChatProvider");
  }
  return ctx;
}
