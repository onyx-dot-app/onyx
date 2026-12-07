// This file configures the initialization of Sentry on the client.
// The added config here will be used whenever a users loads a page in their browser.
// https://docs.sentry.io/platforms/javascript/guides/nextjs/

import * as Sentry from "@sentry/nextjs";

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

export const onRouterTransitionStart = Sentry.captureRouterTransitionStart;
