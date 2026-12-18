"use client";

import type { IncognitoAvailabilityResponse } from "@onyx-ai/shared/api";
import { usePathname } from "@opal/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { subscribeNewSessionNavigation } from "@/lib/navigation/hooks";
import { endIncognitoSession } from "@/app/app/services/lib";

// Shared incognito state so the toggle, submit path, and warning stay in
// sync. Locks once the chat has a message, since the mode pins at creation.
// Availability only gates the toggle. The server enforces it on creation.
interface IncognitoContextValue {
  incognitoAvailable: boolean;
  incognitoEnabled: boolean;
  // Always-current mirror of incognitoEnabled. Send paths must read this at
  // submit time: a stale closure over the boolean submits a persisted chat
  // while the UI shows incognito.
  incognitoEnabledRef: React.RefObject<boolean>;
  incognitoLocked: boolean;
  // Minted when incognito is switched on and sent with every upload, so a file
  // names its session before the first message creates it.
  incognitoSessionId: string | null;
  // Always-current mirror of incognitoSessionId. A send that created a private
  // chat checks it, so a chat of a replaced private session never opens.
  incognitoSessionIdRef: React.RefObject<string | null>;
  toggleIncognito: () => void;
  setIncognitoSessionId: (sessionId: string | null) => void;
  setIncognitoEnabled: (enabled: boolean) => void;
  setIncognitoLocked: (locked: boolean) => void;
}

const IncognitoContext = createContext<IncognitoContextValue | null>(null);

interface IncognitoProviderProps {
  children: React.ReactNode;
}

export function IncognitoProvider({ children }: IncognitoProviderProps) {
  const [incognitoEnabled, setIncognitoEnabledState] = useState(false);
  const incognitoEnabledRef = useRef(false);
  const setIncognitoEnabled = useCallback((enabled: boolean) => {
    incognitoEnabledRef.current = enabled;
    setIncognitoEnabledState(enabled);
  }, []);
  const [incognitoLocked, setIncognitoLocked] = useState(false);

  const { data: availability, mutate: revalidateAvailability } =
    useSWR<IncognitoAvailabilityResponse>(
      SWR_KEYS.incognitoAvailability,
      errorHandlingFetcher,
      {
        // Hiding the toggle is the safe fallback, but a persistent failure
        // otherwise looks identical to the admin turning incognito off.
        onError: (error) =>
          console.error("Failed to load incognito availability:", error),
      }
    );
  const incognitoAvailable = availability?.available ?? false;

  // The provider mounts once for the whole app, so route changes never
  // remount the hook. Revalidating per navigation picks up admin changes to
  // the availability setting or group flags without a hard refresh.
  const pathname = usePathname();
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- revalidates incognito availability from the server on each route change
  useEffect(() => {
    void revalidateAvailability();
  }, [pathname, revalidateAvailability]);

  const [incognitoSessionId, setIncognitoSessionIdState] = useState<
    string | null
  >(null);
  const incognitoSessionIdRef = useRef<string | null>(null);
  const setIncognitoSessionId = useCallback((sessionId: string | null) => {
    incognitoSessionIdRef.current = sessionId;
    setIncognitoSessionIdState(sessionId);
  }, []);
  const toggleIncognito = useCallback(() => {
    if (incognitoLocked) return;
    const next = !incognitoEnabledRef.current;
    setIncognitoSessionId(next ? crypto.randomUUID() : null);
    setIncognitoEnabled(next);
  }, [incognitoLocked, setIncognitoEnabled, setIncognitoSessionId]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- subscribes to new-session navigations in the navigation module store
  useEffect(
    () =>
      subscribeNewSessionNavigation(() => {
        if (!incognitoEnabledRef.current) return;
        setIncognitoSessionId(crypto.randomUUID());
        if (incognitoSessionId) {
          void endIncognitoSession(incognitoSessionId).catch((error: unknown) =>
            console.error("Failed to end discarded incognito session:", error)
          );
        }
      }),
    [incognitoSessionId, setIncognitoSessionId]
  );

  // Memoized so consumers keying callbacks on the context object do not
  // rebuild them on every provider render.
  const value = useMemo(
    () => ({
      incognitoAvailable,
      incognitoEnabled,
      incognitoEnabledRef,
      incognitoLocked,
      incognitoSessionId,
      incognitoSessionIdRef,
      toggleIncognito,
      setIncognitoEnabled,
      setIncognitoSessionId,
      setIncognitoLocked,
    }),
    [
      incognitoAvailable,
      incognitoEnabled,
      incognitoLocked,
      incognitoSessionId,
      toggleIncognito,
      setIncognitoEnabled,
      setIncognitoSessionId,
    ]
  );

  return (
    <IncognitoContext.Provider value={value}>
      {children}
    </IncognitoContext.Provider>
  );
}

export function useIncognito(): IncognitoContextValue {
  const ctx = useContext(IncognitoContext);
  if (!ctx) {
    throw new Error("useIncognito must be used within an IncognitoProvider");
  }
  return ctx;
}

// For components that also render outside the provider (e.g. shared chats),
// where incognito can never be active.
export function useIncognitoOptional(): IncognitoContextValue | null {
  return useContext(IncognitoContext);
}
