import { getRequestConfig } from "next-intl/server";
import { cookies } from "next/headers";
import type { Messages } from "next-intl";

import {
  DEFAULT_LOCALE,
  LOCALE_COOKIE_NAME,
  isSupportedLocale,
  runtimeLocale,
  type Locale,
} from "@/i18n/config";
import { getAuthTypeMetadataSS } from "@/lib/auth/svcSS";
import { fetchStandardSettingsSS } from "@/lib/settings/svcSS";

// Only consulted without a usable locale cookie. Signed-out requests fall back
// to the public /auth/type when GET /settings is denied. Any failure means
// English.
async function workspaceDefaultLocale(): Promise<Locale> {
  const language =
    (await fetchStandardSettingsSS())?.default_language ??
    (await getAuthTypeMetadataSS().catch(() => null))?.defaultLanguage;
  return isSupportedLocale(language) ? language : DEFAULT_LOCALE;
}

export default getRequestConfig(async () => {
  const cookieStore = await cookies();
  const cookieLocale = cookieStore.get(LOCALE_COOKIE_NAME)?.value;
  const locale = isSupportedLocale(cookieLocale)
    ? cookieLocale
    : await workspaceDefaultLocale();

  // Every catalog has every key of en.json: src/i18n/messages/keyParity.ts.
  const { default: messages }: { default: Messages } = await import(
    `@/i18n/messages/${locale}.json`
  );
  return { locale: runtimeLocale(locale), messages };
});
