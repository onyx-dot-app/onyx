"use client";

import { use, type ReactNode } from "react";
import { NextIntlClientProvider, useLocale } from "next-intl";
import { preload } from "react-dom";
import { loadCatalog } from "@/i18n/catalog";
import { messageLocale } from "@/i18n/config";

interface CatalogMessagesProps {
  url: string;
  children: ReactNode;
}

/** Gives the components the catalog at `url`, which holds the messages of the
 * current locale. Every other setting comes from the parent provider. */
export default function CatalogMessages({
  url,
  children,
}: CatalogMessagesProps) {
  const locale = useLocale();
  // The page needs its messages to hydrate, so the browser asks for them before
  // the scripts do. From a server component, the link would miss the head of
  // the document, and the request would queue behind all the scripts.
  preload(url, { as: "fetch", crossOrigin: "anonymous" });
  const messages = use(loadCatalog(messageLocale(locale), url));
  return (
    <NextIntlClientProvider locale={locale} messages={messages}>
      {children}
    </NextIntlClientProvider>
  );
}
