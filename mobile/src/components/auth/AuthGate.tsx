import { router, useSegments } from "expo-router";
import * as React from "react";
import { ActivityIndicator, View } from "react-native";

import { isAuthError } from "@/api/errors";
import { AuthUnreachable } from "@/components/auth/AuthUnreachable";
import { resolveAuthGate } from "@/components/auth/authRoute";
import { useCurrentUser } from "@/hooks/useCurrentUser";
import { useTokenRefresh } from "@/hooks/useTokenRefresh";
import { useSession } from "@/state/session";

function AuthSplash() {
  return (
    <View
      accessibilityViewIsModal
      className="absolute inset-0 items-center justify-center bg-background-neutral-00"
    >
      <ActivityIndicator accessibilityLabel="Loading" />
    </View>
  );
}

export function AuthGate({ children }: { children: React.ReactNode }) {
  const serverUrl = useSession((state) => state.serverUrl);
  const status = useSession((state) => state.status);
  const segments = useSegments();
  const { data, error, isError, isFetching, refetch } = useCurrentUser();
  const authError = isAuthError(error);

  useTokenRefresh(data !== undefined);

  const resolution = resolveAuthGate({
    serverUrl,
    status,
    isAuthed: data !== undefined,
    isAuthError: authError,
    isUnreachable: isError && !authError,
    segments,
  });

  const redirectTo = resolution.kind === "redirect" ? resolution.to : null;
  React.useEffect(() => {
    if (redirectTo) router.replace(redirectTo);
  }, [redirectTo]);

  const overlay =
    resolution.kind === "error" ? (
      <AuthUnreachable onRetry={() => refetch()} retrying={isFetching} />
    ) : resolution.kind !== "render" ? (
      <AuthSplash />
    ) : null;

  return (
    <>
      {children}
      {overlay}
    </>
  );
}
