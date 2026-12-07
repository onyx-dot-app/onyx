"use client";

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

interface IncognitoAvailabilityResponse {
  available: boolean;
}

interface IncognitoContextValue {
  incognitoAvailable: boolean;
  incognitoEnabled: boolean;
  // Always-current mirror of incognitoEnabled. Send paths must read this at
  // submit time: a stale closure over the boolean submits a persisted chat
  // while the UI shows incognito.
  incognitoEnabledRef: React.RefObject<boolean>;
  incognitoLocked: boolean;
  incognitoSessionId: string | null;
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
        onError: (error) =>
          console.error("Failed to load incognito availability:", error),
      }
    );
  const incognitoAvailable = availability?.available ?? false;

  const pathname = usePathname();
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

export function useIncognitoOptional(): IncognitoContextValue | null {
  return useContext(IncognitoContext);
}
