import type { SessionStatus } from "@/state/session";

const AUTH_GROUP = "(auth)";

export type AuthTarget = "/(auth)/connect" | "/(auth)/login" | "/";

export type AuthGateResolution =
  | { kind: "render" }
  | { kind: "splash" }
  | { kind: "error" }
  | { kind: "redirect"; to: AuthTarget };

export interface AuthGateInput {
  serverUrl: string | null;
  status: SessionStatus;
  isAuthed: boolean;
  isAuthError: boolean;
  isUnreachable: boolean;
  segments: readonly string[];
}

export function resolveAuthGate(input: AuthGateInput): AuthGateResolution {
  const { serverUrl, status, isAuthed, isAuthError, isUnreachable, segments } =
    input;
  const inAuthGroup = segments[0] === AUTH_GROUP;
  const authScreen = inAuthGroup ? segments[1] : undefined;

  if (serverUrl === null) {
    return authScreen === "connect"
      ? { kind: "render" }
      : { kind: "redirect", to: "/(auth)/connect" };
  }

  if (status === "anon") {
    return inAuthGroup
      ? { kind: "render" }
      : { kind: "redirect", to: "/(auth)/login" };
  }

  if (isAuthed) {
    return inAuthGroup ? { kind: "redirect", to: "/" } : { kind: "render" };
  }

  if (isAuthError) {
    return inAuthGroup
      ? { kind: "render" }
      : { kind: "redirect", to: "/(auth)/login" };
  }

  if (isUnreachable) {
    return inAuthGroup ? { kind: "render" } : { kind: "error" };
  }

  return inAuthGroup ? { kind: "render" } : { kind: "splash" };
}
