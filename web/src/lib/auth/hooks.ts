"use client";

import { usePathname } from "@opal/navigation";
import {
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { NO_AUTH_USER_ID } from "@/lib/extension/constants";
import { AuthTypeMetadata, SessionEndReason } from "@/lib/auth/types";
import { FetchError } from "@/lib/fetcher";
import { User } from "@/lib/types";
import { getSecondsUntilExpiration } from "@opal/time";
import { logout } from "@/lib/users/svc";
import { useCurrentUser } from "@/lib/users/hooks";
import { isAuthPath } from "@/lib/auth/paths";
import { sessionEndReasonFromErrorCode } from "@/lib/auth/utils";
import { fetchAuthTypeMetadata } from "@/lib/auth/svc";

const REFRESH_INTERVAL = 600000;
const MIN_REFRESH_GAP_MS = REFRESH_INTERVAL - 60000;
const VISIBILITY_REFRESH_GAP_MS = 60000;

export function useAuthTypeMetadata(): {
  authTypeMetadata: AuthTypeMetadata | undefined;
  isLoading: boolean;
  error: Error | undefined;
} {
  const { data, error, isLoading } = useSWR<AuthTypeMetadata>(
    SWR_KEYS.authType,
    fetchAuthTypeMetadata,
    {
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      dedupingInterval: 30_000,
    }
  );

  return { authTypeMetadata: data, isLoading, error };
}

function computeSecondsUntilExpiration(user: User): number | null {
  if (!user.token_expires_at) return null;
  return getSecondsUntilExpiration(new Date(user.token_expires_at));
}

function parseSessionEndReason(error: unknown): SessionEndReason | null {
  if (!(error instanceof FetchError)) return null;
  return sessionEndReasonFromErrorCode(error.info?.error_code);
}

export interface SessionWatcherResult {
  sessionEnded: boolean;
  /** Rejection code from the 403 that ended the session; null when absent. */
  sessionEndReason: SessionEndReason | null;
}

/**
 * Detects whether the user's session has ended mid-use.
 *
 * Schedules a `mutateUser()` call at `token_expires_at` so the server's 403
 * response is the single mechanism for both timer-based and unexpected
 * revocation. The backend transparently refreshes near-expiry OAuth tokens on
 * every request via `_maybe_refresh_oauth_tokens`, so a successful `/api/me`
 * response returns a fresh `token_expires_at` and re-arms the timer.
 *
 * Suppressed on auth routes. Entering `/auth` also resets the
 * hasSeenAuthenticatedUser latch so a lingering 403 can't resurface the
 * "logged out" modal on the login page.
 *
 * Side effect: calls `logout()` to clear the server session on a 403 for a
 * previously-authenticated user.
 */
export function useSessionWatcher(): SessionWatcherResult {
  const pathname = usePathname();
  const inAuthFlow = isAuthPath(pathname);

  const { user, mutateUser, userError } = useCurrentUser();
  const expiryTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [hasSeenAuthenticatedUserState, setHasSeenAuthenticatedUserState] =
    useState(false);
  const [sessionEndReasonState, setSessionEndReasonState] =
    useState<SessionEndReason | null>(null);

  // Entering login/logout is a session boundary: forget the prior session so a
  // lingering 403 can't resurface the "logged out" modal on the login page.
  const hasSeenAuthenticatedUser = inAuthFlow
    ? false
    : user
      ? true
      : hasSeenAuthenticatedUserState;
  if (hasSeenAuthenticatedUserState !== hasSeenAuthenticatedUser) {
    setHasSeenAuthenticatedUserState(hasSeenAuthenticatedUser);
  }

  const sessionEnded =
    !inAuthFlow && userError?.status === 403 && hasSeenAuthenticatedUser;

  // Latch the first 403's reason: a later refetch can reclassify (e.g. EXPIRED
  // becomes UNRECOGNIZED once the server-side grace window lapses) and must
  // not flip the modal copy while it is up.
  const sessionEndReason = !sessionEnded
    ? null
    : sessionEndReasonState === null
      ? parseSessionEndReason(userError)
      : sessionEndReasonState;
  if (sessionEndReasonState !== sessionEndReason) {
    setSessionEndReasonState(sessionEndReason);
  }

  useEffect(() => {
    if (inAuthFlow || !user) return;
    const seconds = computeSecondsUntilExpiration(user);
    if (seconds === null) return;
    if (expiryTimeoutRef.current) clearTimeout(expiryTimeoutRef.current);
    // Fire 2s past the wall: firing at (or, via flooring, just before) it gets
    // a 200 with deep-equal data, which never re-runs this effect — the
    // one-shot timer disarms and the session dies unwatched. A 200 after the
    // wall means the session moved, and its new expiry re-arms us.
    expiryTimeoutRef.current = setTimeout(
      () => mutateUser(),
      (seconds + 2) * 1000
    );
  }, [inAuthFlow, user, mutateUser]);

  useEffect(() => {
    return () => {
      if (expiryTimeoutRef.current) clearTimeout(expiryTimeoutRef.current);
    };
  }, []);

  useEffect(() => {
    if (inAuthFlow) return;
    if (userError?.status === 403 && hasSeenAuthenticatedUser) {
      logout();
    }
  }, [inAuthFlow, userError, hasSeenAuthenticatedUser]);

  return { sessionEnded, sessionEndReason };
}

// Pass-through forwards the logged-in user's OAuth access token, so offer it
// only when users authenticate with an OAuth-capable method (Google/OIDC).
// SAML grants no OAuth token, so a SAML-only deployment must not enable it.
export function useOAuthPassThroughEnabled(): boolean {
  const { authTypeMetadata } = useAuthTypeMetadata();
  return (
    authTypeMetadata?.oauthEnabled === true ||
    (authTypeMetadata?.ssoProviders ?? []).some(
      (p) => p.providerType === "OIDC" || p.providerType === "GOOGLE_OAUTH"
    )
  );
}

export function useTokenRefresh(
  user: User | null,
  authTypeMetadataLoading: boolean,
  onRefreshFail: () => Promise<void>
) {
  const [mountedAt] = useState(() => Date.now());
  const lastAttemptRef = useRef<number>(mountedAt);
  const isFirstLoadRef = useRef(true);

  useEffect(() => {
    // Wait only for the initial metadata load. On persistent error we still
    // refresh so a transient /auth/type failure cannot silently kill sessions.
    if (authTypeMetadataLoading) return;

    if (!user || user.id === NO_AUTH_USER_ID || user.is_anonymous_user) {
      return;
    }

    const refreshTokenPeriodically = async () => {
      const isTimeToRefresh =
        isFirstLoadRef.current ||
        Date.now() - lastAttemptRef.current > MIN_REFRESH_GAP_MS;

      if (!isTimeToRefresh) return;

      isFirstLoadRef.current = false;
      lastAttemptRef.current = Date.now();

      try {
        const response = await fetch("/api/auth/refresh", {
          method: "POST",
          credentials: "include",
        });

        if (response.ok) {
          console.debug("Auth token refreshed successfully");
        } else {
          console.warn("Failed to refresh auth token:", response.status);
          await onRefreshFail();
        }
      } catch (error) {
        console.error("Error refreshing auth token:", error);
      }
    };

    if (!document.hidden) {
      refreshTokenPeriodically();
    }

    const intervalId = setInterval(() => {
      if (document.hidden) return;
      refreshTokenPeriodically();
    }, REFRESH_INTERVAL);

    const handleVisibilityChange = () => {
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastAttemptRef.current > VISIBILITY_REFRESH_GAP_MS
      ) {
        refreshTokenPeriodically();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      clearInterval(intervalId);
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    };
  }, [user, authTypeMetadataLoading, onRefreshFail]);
}

/**
 * Tells React about the values that the browser put in the server's fields,
 * such as a saved login. React keeps such a value in the field at hydration,
 * but fires no change event for it, so the form would not have it. Call it in
 * the page that holds the form: a part of the document hydrates as one, and
 * the parts above it hydrate first.
 */
export function useEarlyValues(rootRef: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const inputs = [...(rootRef.current?.querySelectorAll("input") ?? [])];
    // Hydration sets `defaultValue` to the value that React rendered.
    const early = inputs
      .filter((input) => input.value !== input.defaultValue)
      .map((input) => ({ input, value: input.value }));
    // After this commit, so the form renders between two fields: Formik
    // validates a change against the values of its last render.
    queueMicrotask(() => {
      for (const { input, value } of early) {
        // React drops an event for a value that it knows, and it does not see
        // a value that the native setter writes.
        input.value = "";
        Object.getOwnPropertyDescriptor(
          HTMLInputElement.prototype,
          "value"
        )?.set?.call(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  }, [rootRef]);
}
