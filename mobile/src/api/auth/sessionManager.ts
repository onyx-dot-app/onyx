import { runBrowserSso } from "@/api/auth/browserSso";
import type { ProviderDescriptor } from "@/api/auth/providers";
import { apiFetch } from "@/api/client";
import {
  getInFlightRefresh,
  setInFlightRefresh,
} from "@/api/auth/refreshState";
import { setToken } from "@/api/auth/tokenStore";
import { isAuthError } from "@/api/errors";
import { useToolQuestionUi } from "@/chat/toolQuestions";
import { toast } from "@/hooks/useToast";
import { persister, queryClient } from "@/query/client";
import { getStoredServerUrl, useSession } from "@/state/session";
import { useUserFileStore } from "@/state/userFileStore";

export interface BearerTokenResponse {
  access_token: string;
  token_type: string;
}

export type LoginMethod =
  | { kind: "password"; email: string; password: string }
  | { kind: "browser"; provider: ProviderDescriptor };

const LOGIN_PATH = "/auth/mobile/login";
const REFRESH_PATH = "/auth/mobile/refresh";
const LOGOUT_PATH = "/auth/mobile/logout";
const SSO_EXCHANGE_PATH = "/auth/mobile/sso/exchange";
const REGISTER_PATH = "/auth/register";

let sessionEpoch = 0;

function sameSession(epoch: number, serverUrl: string | null): boolean {
  return sessionEpoch === epoch && getStoredServerUrl() === serverUrl;
}

async function purgeCache(): Promise<void> {
  queryClient.clear();
  useUserFileStore.getState().reset();
  useToolQuestionUi.getState().reset();
  toast.clearAll();
  await persister.removeClient();
}

function passwordForm(email: string, password: string): URLSearchParams {
  const form = new URLSearchParams();
  form.set("username", email);
  form.set("password", password);
  return form;
}

async function installSession(accessToken: string): Promise<void> {
  sessionEpoch += 1;
  await setToken(accessToken);
  await purgeCache();
  useSession.getState().setStatus("authed");
}

async function passwordLogin(email: string, password: string): Promise<string> {
  const res = await apiFetch<BearerTokenResponse>(LOGIN_PATH, {
    method: "POST",
    auth: false,
    body: passwordForm(email, password),
  });
  return res.access_token;
}

async function browserLogin(provider: ProviderDescriptor): Promise<string> {
  const { code, codeVerifier } = await runBrowserSso(provider);
  const res = await apiFetch<BearerTokenResponse>(SSO_EXCHANGE_PATH, {
    method: "POST",
    auth: false,
    body: { code, code_verifier: codeVerifier },
  });
  return res.access_token;
}

export async function login(method: LoginMethod): Promise<void> {
  const accessToken =
    method.kind === "password"
      ? await passwordLogin(method.email, method.password)
      : await browserLogin(method.provider);
  await installSession(accessToken);
}

// The account exists (auto-login failed, e.g. email verification required), so the UI must say "sign in", not "signup failed".
export class PostRegisterLoginError extends Error {
  readonly loginError: unknown;
  constructor(loginError: unknown) {
    super("Account created but automatic sign-in failed");
    this.name = "PostRegisterLoginError";
    this.loginError = loginError;
  }
}

export async function register(params: {
  email: string;
  password: string;
}): Promise<void> {
  await apiFetch<unknown>(REGISTER_PATH, {
    method: "POST",
    auth: false,
    body: { email: params.email, password: params.password },
  });
  try {
    await login({
      kind: "password",
      email: params.email,
      password: params.password,
    });
  } catch (loginError) {
    throw new PostRegisterLoginError(loginError);
  }
}

export async function clearLocalSession(): Promise<void> {
  sessionEpoch += 1;
  await setToken(null);
  await purgeCache();
  useSession.getState().setStatus("anon");
}

export async function logout(): Promise<void> {
  try {
    await apiFetch<void>(LOGOUT_PATH, { method: "POST" });
  } catch (err) {
    console.warn("Mobile logout: server-side token revocation failed", err);
  }
  await clearLocalSession();
}

export function refreshToken(): Promise<string | null> {
  const pending = getInFlightRefresh();
  if (pending) return pending;
  const startedEpoch = sessionEpoch;
  const startedServerUrl = getStoredServerUrl();
  const refresh = (async () => {
    try {
      const res = await apiFetch<BearerTokenResponse>(REFRESH_PATH, {
        method: "POST",
        auth: "stored",
      });
      if (!sameSession(startedEpoch, startedServerUrl)) return null;
      await setToken(res.access_token);
      useSession.getState().setStatus("authed");
      return res.access_token;
    } catch (err) {
      if (isAuthError(err)) {
        if (sameSession(startedEpoch, startedServerUrl)) {
          try {
            await clearLocalSession();
          } catch (clearError) {
            console.warn("Mobile session clear failed", clearError);
          }
        }
        return null;
      }
      console.warn("Mobile token refresh failed", err);
      throw err;
    } finally {
      setInFlightRefresh(null);
    }
  })();
  setInFlightRefresh(refresh);
  return refresh;
}

export function __resetSessionStateForTests(): void {
  sessionEpoch = 0;
  setInFlightRefresh(null);
}

export { getValidToken } from "@/api/auth/refreshState";
