import type { ReactNode } from "react";
import { NextIntlClientProvider, type Locale } from "next-intl";
import CatalogMessages from "@/i18n/CatalogMessages";
import { CATALOG_URLS } from "@/i18n/catalogUrls";
import { messageLocale } from "@/i18n/config";

interface CatalogProviderProps {
  locale: Locale;
  children: ReactNode;
}

/**
 * The root provider of the UI text. The browser loads the catalog from its own
 * file, which it caches. In the document, the catalog would be five sixths of
 * the HTML, and the browser would download it again on each page load.
 */
export default function CatalogProvider({
  locale,
  children,
}: CatalogProviderProps) {
  const url = String(CATALOG_URLS[messageLocale(locale)]);
  return (
    // `null`, or next-intl puts the whole catalog in the document.
    <NextIntlClientProvider locale={locale} messages={null}>
      <CatalogMessages url={url}>{children}</CatalogMessages>
    </NextIntlClientProvider>
  );
}
