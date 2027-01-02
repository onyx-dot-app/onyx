// This file configures the initialization of Sentry on the client.
// The added config here will be used whenever a users loads a page in their browser.
// https://docs.sentry.io/platforms/javascript/guides/nextjs/

import * as Sentry from "@sentry/nextjs";
import { listenForHistoryGuards } from "@opal/navigation";

if (process.env.NEXT_PUBLIC_SENTRY_DSN) {
  Sentry.init({
    dsn: process.env.NEXT_PUBLIC_SENTRY_DSN,
    release: process.env.SENTRY_RELEASE,

    debug: false,

    integrations: [],

    tracesSampleRate: 0.0,
    profilesSampleRate: 0.0,
  });
}

// Before hydration, so the guard of unsaved changes sees Back and Forward
// before the router's own popstate listener does.
listenForHistoryGuards();

// This export will instrument router navigations, and is only relevant if you enable tracing.
// `captureRouterTransitionStart` is available from SDK version 9.12.0 onwards
export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
