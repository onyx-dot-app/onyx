"use client";

import { useSyncExternalStore, type ReactNode } from "react";
import { NextIntlClientProvider, useLocale } from "next-intl";

interface BrowserTimeZoneProviderProps {
  children: ReactNode;
}

const subscribe = () => () => {};
const browserTimeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
const serverTimeZone = () => undefined;

/** Formats dates in the viewer's time zone. The root provider gets the
 * server's zone, usually UTC. The server render and hydration keep that zone,
 * so the markup matches; the client then renders again with the browser's
 * zone. Every other setting comes from the parent provider. */
export default function BrowserTimeZoneProvider({
  children,
}: BrowserTimeZoneProviderProps) {
  const locale = useLocale();
  const timeZone = useSyncExternalStore(
    subscribe,
    browserTimeZone,
    serverTimeZone
  );
  return (
    <NextIntlClientProvider locale={locale} timeZone={timeZone}>
      {children}
    </NextIntlClientProvider>
  );
}
