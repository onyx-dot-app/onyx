// Locale registry for the web UI.
//
// Must stay in sync with the backend `SupportedLanguage` enum in
// backend/onyx/db/enums.py — config.test.ts pins this list, and
// `PATCH /user/language` rejects values outside that enum.
export const SUPPORTED_LOCALES = [
  "en",
  "es",
  "pt",
  "fr",
  "de",
  "ja",
  "zh",
  "ko",
  "ar",
] as const;

export type Locale = (typeof SUPPORTED_LOCALES)[number];

export const DEFAULT_LOCALE: Locale = "en";

export const LOCALE_COOKIE_NAME = "NEXT_LOCALE";

export const LOCALE_ENDONYMS = {
  en: "English",
  es: "Español",
  pt: "Português",
  fr: "Français",
  de: "Deutsch",
  ja: "日本語",
  zh: "简体中文",
  ko: "한국어",
  ar: "العربية",
} satisfies Record<Locale, string>;

export const LOCALE_OPTIONS: { value: Locale; title: string }[] =
  SUPPORTED_LOCALES.map((locale) => ({
    value: locale,
    title: LOCALE_ENDONYMS[locale],
  }));

export function isSupportedLocale(
  value: string | null | undefined
): value is Locale {
  // SAFETY: the cast narrows only to satisfy the readonly-array
  // `includes` signature. Membership is still checked at runtime.
  return SUPPORTED_LOCALES.includes(value as Locale);
}

export const RTL_LOCALES: readonly Locale[] = ["ar"];

export type HtmlDir = "ltr" | "rtl";

export function htmlDirForLocale(locale: Locale): HtmlDir {
  return RTL_LOCALES.includes(locale) ? "rtl" : "ltr";
}

const NUMBERING_SYSTEMS: Partial<Record<Locale, string>> = { ar: "arab" };

export type RuntimeLocale = Locale | `${Locale}-u-nu-${string}`;

/** The locale handed to next-intl and Intl for a UI language. */
export function runtimeLocale(locale: Locale): RuntimeLocale {
  const system = NUMBERING_SYSTEMS[locale];
  return system ? `${locale}-u-nu-${system}` : locale;
}

/** The UI language behind a runtime tag ("ar-u-nu-arab" is "ar"). Unknown tags fall back to English. */
export function messageLocale(locale: string): Locale {
  const base = locale.split("-u-")[0] ?? locale;
  return isSupportedLocale(base) ? base : DEFAULT_LOCALE;
}
