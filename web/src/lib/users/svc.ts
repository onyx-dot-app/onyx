import { mutate } from "swr";
import { PROMPT_HANDOFF_KEY_PREFIX } from "@/lib/chat/promptHandoff";
import { clearWindowPlaces } from "@/lib/sidebar/windowPlaces";
import { User, UserPersonalization } from "@/lib/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import type {
  CustomRefreshTokenResponse,
  UserIdentity,
} from "@/lib/users/types";
import { CHAT_PANEL_STORAGE_PREFIX } from "@/lib/chat/rightPanel";
import {
  draftKey,
  invalidateChatDraftWrites,
  type DraftStorage,
} from "@/hooks/useDraft";
import { useUnseenRuns } from "@/lib/chat/runStatus";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";

export function checkUserIsNoAuthUser(userId: string): boolean {
  return userId === "__no_auth_user__";
}

export async function getCurrentUser(): Promise<User | null> {
  const response = await fetch("/api/me", {
    credentials: "include",
  });
  if (!response.ok) {
    return null;
  }
  const user: User = await response.json();
  return user;
}

/** Refetches `/api/me`. When the session has ended, its 403 makes the session
 * watcher show the session-ended modal. */
export async function revalidateCurrentUser(): Promise<void> {
  await mutate(SWR_KEYS.me);
}

/** Removes every key that starts with one of `prefixes`. */
function removeStorageKeys(kind: DraftStorage, prefixes: string[]) {
  try {
    const storage =
      kind === "local" ? window.localStorage : window.sessionStorage;
    for (let index = storage.length - 1; index >= 0; index--) {
      const key = storage.key(index);
      if (key && prefixes.some((prefix) => key.startsWith(prefix))) {
        storage.removeItem(key);
      }
    }
  } catch {
    // Disabled browser storage must not prevent logout.
  }
}

/**
 * Removes what this browser keeps for the signed-in user. Call it after the
 * server ends the session.
 */
export async function clearSignedOutState(): Promise<void> {
  invalidateChatDraftWrites();
  removeStorageKeys("session", [
    "onyx:craft:",
    draftKey("craft", ""),
    draftKey("scheduledTask", ""),
    PROMPT_HANDOFF_KEY_PREFIX,
    CHAT_PANEL_STORAGE_PREFIX,
  ]);
  useChatSessionStore.getState().suppressRunMarkers();
  useUnseenRuns.getState().clearAll();
  clearWindowPlaces();
  removeStorageKeys("local", [draftKey("chat", "")]);
  // Drop the cached /api/me so any subsequent useCurrentUser read does not
  // hand callers the just-signed-out user from the SWR dedup window.
  await mutate(SWR_KEYS.me, null, { revalidate: false });
}

export async function logout(): Promise<Response> {
  const response = await fetch("/auth/logout", {
    method: "POST",
    credentials: "include",
  });
  if (response.ok) {
    await clearSignedOutState();
  }
  return response;
}

export async function basicLogin(
  email: string,
  password: string,
  captchaToken?: string
): Promise<Response> {
  const params = new URLSearchParams([
    ["username", email],
    ["password", password],
  ]);

  const headers: Record<string, string> = {
    "Content-Type": "application/x-www-form-urlencoded",
  };
  if (captchaToken) {
    headers["X-Captcha-Token"] = captchaToken;
  }

  return fetch("/api/auth/login", {
    method: "POST",
    credentials: "include",
    headers,
    body: params,
  });
}

export async function basicSignup(
  email: string,
  password: string,
  referralSource?: string,
  captchaToken?: string
): Promise<Response> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };

  if (captchaToken) {
    headers["X-Captcha-Token"] = captchaToken;
  }

  return fetch("/api/auth/register", {
    method: "POST",
    credentials: "include",
    headers,
    body: JSON.stringify({
      email,
      username: email,
      password,
      referral_source: referralSource,
      captcha_token: captchaToken,
    }),
  });
}

export async function refreshToken(
  customRefreshUrl: string
): Promise<CustomRefreshTokenResponse | null> {
  try {
    console.debug("Sending request to custom refresh URL");
    const url = customRefreshUrl.startsWith("http")
      ? new URL(customRefreshUrl)
      : new URL(customRefreshUrl, window.location.origin);
    url.searchParams.append("info", "json");
    url.searchParams.append("access_token_refresh_interval", "3600");

    const response = await fetch(url.toString());
    if (!response.ok) {
      console.error(`Failed to refresh token: ${await response.text()}`);
      return null;
    }

    return await response.json();
  } catch (error) {
    console.error("Error refreshing token:", error);
    throw error;
  }
}

/** The name Onyx calls the user: the preferred name, else the full name. */
export function getUserAddressedName(user: User | null): string | null {
  return (
    user?.personalization?.preferred_name || user?.personalization?.name || null
  );
}

/**
 * URL of a user's profile photo, or null when they have none. The file id
 * makes a replaced photo a new URL, so the browser can cache each one forever.
 */
export function buildUserProfileImageUrl(
  user: Pick<UserIdentity, "id" | "profile_image_file_id"> | null | undefined
): string | null {
  if (!user?.id || !user.profile_image_file_id) return null;
  return `/api/user/${encodeURIComponent(user.id)}/profile-image?v=${encodeURIComponent(user.profile_image_file_id)}`;
}

/** The signed-in user as other users see them. */
export function userIdentity(user: User | null): UserIdentity {
  if (!user) return { email: getUserEmail(user), personal_name: "Anonymous" };
  return {
    id: user.id,
    email: getUserEmail(user),
    personal_name: user.personalization?.name,
    preferred_name: user.personalization?.preferred_name,
    profile_image_file_id: user.profile_image_file_id,
  };
}

/** The part of an email before the "@". */
function emailUsername(email: string): string {
  const atIndex = email.indexOf("@");
  return atIndex >= 0 ? email.substring(0, atIndex) : email;
}

/** The name a user goes by: the nickname, else the name. Null when the user gave neither. */
export function getUserName(user: UserIdentity): string | null {
  return user.preferred_name?.trim() || user.personal_name?.trim() || null;
}

/** A user's name on screen: the name they go by, else the email's username. */
export function getUserDisplayName(user: UserIdentity): string {
  return getUserName(user) ?? emailUsername(user.email);
}

export function getUserEmail(user: User | null): string {
  if (user?.email) return user.email;
  return "anonymous@email.com";
}

const STARTS_WITH_LETTER = /^\p{L}/u;

/**
 * Two letters from a text: the first letter of its first and last words, or
 * the first two letters of its only word. Words that do not start with a
 * letter do not count. Null when no word counts.
 */
function initialsOf(text: string, separator: RegExp): string | null {
  const words = text
    .split(separator)
    .filter((word) => STARTS_WITH_LETTER.test(word));
  const first = words[0];
  const last = words[words.length - 1];
  if (first === undefined || last === undefined) return null;
  // By code point, so a letter outside the basic plane stays whole.
  const letters =
    words.length > 1
      ? [Array.from(first)[0], Array.from(last)[0]]
      : Array.from(first)
          .filter((letter) => STARTS_WITH_LETTER.test(letter))
          .slice(0, 2);
  // One character for each letter: the capital of "ß" is two.
  return letters
    .map((letter) => Array.from(letter?.toUpperCase() ?? "")[0] ?? "")
    .join("");
}

/**
 * A user's initials: from the nickname, else the name, else the email's
 * username. A username with no letters gives its first two characters. Null
 * only when the email has no username.
 */
export function getUserInitials(user: UserIdentity): string | null {
  for (const name of [user.preferred_name, user.personal_name]) {
    const initials = name ? initialsOf(name, /\s+/) : null;
    if (initials) return initials;
  }
  const username = emailUsername(user.email);
  return (
    initialsOf(username, /[._+-]+/) ||
    Array.from(username).slice(0, 2).join("").toUpperCase() ||
    null
  );
}

export async function updateUserPersonalization(
  personalization: Partial<UserPersonalization>
): Promise<Response> {
  return fetch(`/api/user/personalization`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(personalization),
  });
}
