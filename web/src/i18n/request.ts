import { getRequestConfig } from "next-intl/server";
import { cookies } from "next/headers";

import {
  DEFAULT_LOCALE,
  LOCALE_COOKIE_NAME,
  isSupportedLocale,
  runtimeLocale,
  type Locale,
} from "@/i18n/config";
import englishMessages from "@/i18n/messages/en.json";
import { getAuthTypeMetadataSS } from "@/lib/auth/svcSS";
import { fetchStandardSettingsSS } from "@/lib/settings/svcSS";

type MessageTree = { [key: string]: string | MessageTree };

function withEnglishFallback(base: MessageTree, overlay: MessageTree) {
  const merged = { ...base };
  for (const [key, value] of Object.entries(overlay)) {
    const baseValue = merged[key];
    merged[key] =
      typeof value === "object" &&
      value !== null &&
      typeof baseValue === "object" &&
      baseValue !== null
        ? withEnglishFallback(baseValue, value)
        : value;
  }
  return merged;
}

// SAFETY: catalog files are JSON objects whose values are strings or nested
// objects of the same shape; the i18n catalog test enforces this.
const english = englishMessages as MessageTree;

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

  const messages =
    locale === DEFAULT_LOCALE
      ? english
      : withEnglishFallback(
          english,
          // SAFETY: same catalog shape as en.json, enforced by the i18n catalog test.
          (await import(`@/i18n/messages/${locale}.json`))
            .default as MessageTree
        );
  return { locale: runtimeLocale(locale), messages };
});
