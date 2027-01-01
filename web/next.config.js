const { withSentryConfig } = require("@sentry/nextjs/config");
const { PHASE_DEVELOPMENT_SERVER } = require("next/constants");
const createNextIntlPlugin = require("next-intl/plugin");

const withNextIntl = createNextIntlPlugin("./src/i18n/request.ts");

/** @type {import('next').NextConfig} */
const nextConfig = {
  productionBrowserSourceMaps: false,
  poweredByHeader: false,
  // React sends the page's preloads as a `Link` response header too, up to
  // this length. Next's default of 6000 is more than the 4 KB that nginx
  // reads a response's headers into by default, and nginx then answers 502.
  reactMaxHeadersLength: 2000,
  output: "standalone",
  typescript: {
    ignoreBuildErrors: process.env.SKIP_TYPE_CHECK === "1",
  },
  experimental: {
    // TypeScript 7 has no classic JS API, so `next build` must type-check
    // through the `tsc` CLI.
    useTypeScriptCli: true,
    // Next truncates larger bodies before they reach the API catch-all. This
    // applies when requests reach Next directly (local dev); nginx and the Helm
    // ingress send /api to the backend. Browser file chooser uploads allow
    // 50 MiB in all, plus the multipart overhead.
    proxyClientMaxBodySize: "64mb",
  },
  transpilePackages: ["@onyx-ai/opal", "@onyx-ai/shared"],
  typedRoutes: true,
  // `next dev` otherwise appends its own managed block to web/AGENTS.md on every
  // start, which dirties the tree. Keep our agent instructions author-owned.
  agentRules: false,
  // NOTE: `reactCompiler` is set per-phase in module.exports below — enabled for
  // builds, disabled for the dev server. See the comment there for the rationale.
  // Pin the workspace root to this directory so Turbopack resolves modules
  // against web/bun.lock. Without this, Next.js detects multiple lockfiles
  // (the repo-root bun.lock and web/bun.lock) and infers the wrong root.
  turbopack: {
    root: __dirname,
  },
  images: {
    remotePatterns: [
      {
        protocol: "https",
        hostname: "www.google.com",
        port: "",
        pathname: "/s2/favicons/**",
      },
    ],
    unoptimized: true, // Disable image optimization to avoid requiring Sharp
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          {
            key: "Strict-Transport-Security",
            value: "max-age=63072000; includeSubDomains; preload",
          },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
          {
            key: "X-Content-Type-Options",
            value: "nosniff",
          },
          {
            key: "Permissions-Policy",
            value:
              "accelerometer=(), ambient-light-sensor=(), autoplay=(), battery=(), camera=(), cross-origin-isolated=(), display-capture=(), document-domain=(), encrypted-media=(), execution-while-not-rendered=(), execution-while-out-of-viewport=(), fullscreen=(), geolocation=(), gyroscope=(), keyboard-map=(), magnetometer=(), microphone=(self), midi=(), navigation-override=(), payment=(), picture-in-picture=(), publickey-credentials-get=(), screen-wake-lock=(), sync-xhr=(), usb=(), web-share=(), xr-spatial-tracking=()",
          },
        ],
      },
      // Chat visuals run in sandboxed frames with an opaque origin, which
      // load the interface fonts and the icon font as cross-origin requests.
      ...[
        "/_next/static/media/:path*",
        "/fonts/:path*",
        "/widget-libs/:path*",
      ].map((source) => ({
        source,
        headers: [{ key: "Access-Control-Allow-Origin", value: "*" }],
      })),
    ];
  },
  async rewrites() {
    return [
      // The chat browser's websocket: in dev the page's
      // origin passes the upgrade and the auth cookie on to the backend
      {
        source: "/api/chat/sessions/:sessionId/browser/ws",
        destination: `${
          process.env.INTERNAL_URL || "http://localhost:8080"
        }/chat/sessions/:sessionId/browser/ws`,
      },
      {
        source: "/api/chat/browser/extension/ws",
        destination: `${
          process.env.INTERNAL_URL || "http://localhost:8080"
        }/chat/browser/extension/ws`,
      },
      {
        source: "/ph_ingest/static/:path*",
        destination: "https://us-assets.i.posthog.com/static/:path*",
      },
      {
        source: "/ph_ingest/:path*",
        destination: `${
          process.env.NEXT_PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com"
        }/:path*`,
      },
      {
        source: "/api/docs/:path*", // catch /api/docs and /api/docs/...
        destination: `${
          process.env.INTERNAL_URL || "http://localhost:8080"
        }/docs/:path*`,
      },
      {
        source: "/api/docs", // if you also need the exact /api/docs
        destination: `${
          process.env.INTERNAL_URL || "http://localhost:8080"
        }/docs`,
      },
      {
        source: "/openapi.json",
        destination: `${
          process.env.INTERNAL_URL || "http://localhost:8080"
        }/openapi.json`,
      },
    ];
  },
  async redirects() {
    return [
      // Scheduled tasks are now automations. Notifications and saved links
      // still use the old pages; an automation keeps its id.
      {
        source: "/app/scheduled-tasks/:path*",
        destination: "/app/automations/:path*",
        permanent: false,
      },
      {
        source: "/app/agents",
        destination: "/app/customize/agents",
        permanent: false,
      },
      {
        source: "/app/agents/create",
        destination: "/app/customize/agents/new",
        permanent: false,
      },
      {
        source: "/app/agents/edit/:id(\\d+)",
        destination: "/app/customize/agents/:id?tab=overview&edit=1",
        permanent: false,
      },
      // A shared chat opens in the chat's page. Share links sent before the
      // change keep working; the query (a file link's artifact) carries over.
      {
        source: "/app/shared/:chatId",
        destination: "/app?sharedChatId=:chatId",
        permanent: false,
      },
      {
        source: "/chat",
        destination: "/app",
        permanent: true,
      },
      {
        source: "/app/nrf/side-panel",
        destination: "/nrf/side-panel",
        permanent: true,
      },
      {
        source: "/app/nrf",
        destination: "/nrf",
        permanent: true,
      },
      {
        source: "/chat/:path*",
        destination: "/app/:path*",
        permanent: true,
      },
      {
        source: "/app/settings/general",
        destination: "/app/settings/account",
        permanent: true,
      },
      {
        source: "/app/settings/accounts-access",
        destination: "/app/settings/third-party-access",
        permanent: true,
      },
      // Legacy /assistants → /agents redirects (added in PR #8869).
      // Preserves backward compatibility for bookmarks, shared links, and
      // hardcoded URLs that still reference the old /assistants paths.
      // TODO: Remove these redirects in v4.0 — https://linear.app/onyx-app/issue/ENG-3771
      {
        source: "/admin/security",
        destination: "/admin/security-and-hardening",
        permanent: true,
      },
      {
        source: "/admin/assistants",
        destination: "/admin/agents",
        permanent: true,
      },
      {
        source: "/admin/performance/usage",
        destination: "/admin/usage-and-analytics",
        permanent: true,
      },
      {
        source: "/ee/admin/performance/usage",
        destination: "/ee/admin/usage-and-analytics",
        permanent: true,
      },
      {
        source: "/admin/performance/query-history/:path*",
        destination: "/admin/query-history/:path*",
        permanent: true,
      },
      {
        source: "/ee/admin/performance/query-history/:path*",
        destination: "/ee/admin/query-history/:path*",
        permanent: true,
      },
      {
        source: "/admin/performance/analytics",
        destination: "/admin/usage-and-analytics?tab=analytics",
        permanent: true,
      },
      {
        source: "/ee/admin/performance/analytics",
        destination: "/ee/admin/usage-and-analytics?tab=analytics",
        permanent: true,
      },
      {
        source: "/admin/mcp-actions/:path*",
        destination: "/admin/integrations",
        permanent: false,
      },
      // Sandbox status moved into Service Status.
      {
        source: "/admin/sandbox",
        destination: "/admin/service-status",
        permanent: false,
      },
      {
        source: "/admin/openapi-actions",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/admin/craft/apps",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/admin/plugins/mcp/:id",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/admin/plugins/openapi/:id",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/admin/plugins/external-app/:id",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/app/customize/plugins/marketplaces",
        destination: "/app/customize/plugins#marketplaces",
        permanent: true,
      },
      {
        source: "/app/plugins",
        destination: "/app/customize/plugins",
        permanent: false,
      },
      {
        source: "/app/plugins/:pluginId",
        destination: "/app/customize/plugins/:pluginId",
        permanent: false,
      },
      {
        source: "/craft/v1/skills",
        destination: "/app/customize/skills",
        permanent: false,
      },
      {
        source: "/craft/v1/skills/new",
        destination: "/app/customize/skills/new",
        permanent: false,
      },
      {
        source: "/craft/v1/skills/edit/:id",
        destination: "/app/customize/skills/:id?edit=1",
        permanent: false,
      },
      {
        source: "/craft/v1/plugins",
        destination: "/app/customize/integrations",
        permanent: false,
      },
      // Craft was removed. Its task pages go to Automations (a task keeps
      // its id), its skill and plugin pages to Customize, its app pages to
      // Integrations, its admin pages to Chat Preferences, and the rest to
      // chat.
      {
        source: "/craft/v1/tasks",
        destination: "/app/automations",
        permanent: false,
      },
      {
        source: "/craft/v1/tasks/new",
        destination: "/app/automations/new",
        permanent: false,
      },
      {
        source: "/craft/v1/tasks/:taskId",
        destination: "/app/automations/:taskId",
        permanent: false,
      },
      {
        source: "/craft/v1/tasks/:taskId/edit",
        destination: "/app/automations/:taskId/edit",
        permanent: false,
      },
      {
        source: "/craft/v1/apps",
        destination: "/app/customize/integrations",
        permanent: false,
      },
      {
        source: "/craft/v1/apps/:page(admin|manage)",
        destination: "/admin/integrations",
        permanent: false,
      },
      {
        source: "/craft",
        destination: "/app",
        permanent: false,
      },
      {
        source: "/craft/:path*",
        destination: "/app",
        permanent: false,
      },
      {
        source: "/admin/craft/:path*",
        destination: "/admin/chat-preferences",
        permanent: false,
      },
      {
        source: "/admin/configuration/craft",
        destination: "/admin/chat-preferences",
        permanent: false,
      },
      {
        source: "/admin/assistants/:path*",
        destination: "/admin/agents/:path*",
        permanent: true,
      },
      {
        source: "/ee/assistants/:path*",
        destination: "/ee/agents/:path*",
        permanent: true,
      },
      // Next.js does not chain redirects, so these two point at the flattened
      // paths directly rather than at their old /admin/configuration/ targets.
      {
        source: "/admin/configuration/search",
        destination: "/admin/index-settings",
        permanent: true,
      },
      {
        source: "/admin/configuration/llm",
        destination: "/admin/default-models",
        permanent: true,
      },
      // Legacy /admin/configuration/* → /admin/* redirects. The segment provided no additional value.
      {
        source: "/admin/configuration/chat-preferences",
        destination: "/admin/chat-preferences",
        permanent: true,
      },
      {
        source: "/admin/configuration/code-interpreter",
        destination: "/admin/chat-preferences",
        permanent: true,
      },
      {
        source: "/admin/code-interpreter",
        destination: "/admin/chat-preferences",
        permanent: true,
      },
      {
        source: "/admin/configuration/document-processing",
        destination: "/admin/document-processing",
        permanent: true,
      },
      // Language Models and Image Generation merged into Default Models; Decision Models
      // only set up providers, which AI Providers now does.
      {
        source: "/admin/chat-image-models",
        destination: "/admin/default-models",
        permanent: true,
      },
      {
        source: "/admin/decision-models",
        destination: "/admin/ai-providers",
        permanent: true,
      },
      {
        source: "/admin/ai-models",
        destination: "/admin/ai-providers",
        permanent: true,
      },
      {
        source: "/admin/language-models",
        destination: "/admin/default-models",
        permanent: true,
      },
      {
        source: "/admin/configuration/image-generation",
        destination: "/admin/default-models",
        permanent: true,
      },
      {
        source: "/admin/image-generation",
        destination: "/admin/default-models",
        permanent: true,
      },
      {
        source: "/admin/configuration/index-settings",
        destination: "/admin/index-settings",
        permanent: true,
      },
      {
        source: "/admin/configuration/language-models",
        destination: "/admin/default-models",
        permanent: true,
      },
      {
        source: "/admin/configuration/voice",
        destination: "/admin/ai-providers",
        permanent: true,
      },
      // Voice providers are set up on AI Providers; the defaults are on
      // Default Models.
      {
        source: "/admin/voice",
        destination: "/admin/ai-providers",
        permanent: true,
      },
      {
        source: "/admin/configuration/web-search",
        destination: "/admin/web-search",
        permanent: true,
      },
      {
        source: "/admin/add-connector",
        destination: "/admin/connectors",
        permanent: true,
      },
      // The indexing status page moved from /admin/indexing/status to
      // /admin/indexing-status; the /indexing/ segment held nothing else.
      {
        source: "/admin/indexing/status",
        destination: "/admin/indexing-status",
        permanent: true,
      },
      // Legacy /admin/actions/* → /admin/*. Only `mcp` and `open-api` held a
      // real page; `actions`, `new`, `edit-mcp` and `edit/:toolId` were all
      // redirect pages pointing at the MCP list, so they redirect there too.
      {
        source: "/admin/actions/mcp",
        destination: "/admin/mcp-actions",
        permanent: true,
      },
      {
        source: "/admin/actions/open-api",
        destination: "/admin/openapi-actions",
        permanent: true,
      },
      {
        source: "/admin/actions",
        destination: "/admin/mcp-actions",
        permanent: true,
      },
      {
        source: "/admin/actions/new",
        destination: "/admin/mcp-actions",
        permanent: true,
      },
      {
        source: "/admin/actions/edit-mcp",
        destination: "/admin/mcp-actions",
        permanent: true,
      },
      {
        source: "/admin/actions/edit/:toolId",
        destination: "/admin/mcp-actions",
        permanent: true,
      },
    ];
  },
};

// Sentry configuration for error monitoring:
// - Without SENTRY_AUTH_TOKEN and NEXT_PUBLIC_SENTRY_DSN: Sentry is completely disabled
// - With both configured: Capture errors and limited performance data

const sentryEnabled = Boolean(
  process.env.SENTRY_AUTH_TOKEN && process.env.NEXT_PUBLIC_SENTRY_DSN
);

const sentryWebpackPluginOptions = {
  org: process.env.SENTRY_ORG || "onyx-vl",
  project: process.env.SENTRY_PROJECT || "onyx-web",
  authToken: process.env.SENTRY_AUTH_TOKEN,
  silent: !sentryEnabled, // Silence output when Sentry is disabled
  dryRun: !sentryEnabled, // Don't upload source maps when Sentry is disabled
  ...(sentryEnabled && {
    sourceMaps: {
      include: ["./.next"],
      ignore: ["node_modules"],
      urlPrefix: "~/_next",
      stripPrefix: ["webpack://_N_E/"],
      validate: true,
      cleanArtifacts: true,
    },
  }),
};

// Export the module with conditional Sentry configuration.
//
// React Compiler is a production runtime optimization (automatic memoization). It
// provides no runtime benefit during local development, but it is expensive in the
// dev server: under Turbopack there is no native SWC path, so Next runs
// `babel-plugin-react-compiler` through a JS babel-loader that Turbopack executes
// in a pool of per-CPU-core worker subprocesses. On a many-core machine this roughly
// doubles dev-server peak memory and adds ~35-50% to route compile times.
//
// So enable it for builds (`next build`) and disable it for the dev server
// (`next dev`). Set ENABLE_REACT_COMPILER=1 to force it on locally when you want to
// validate React Compiler behavior in dev.
module.exports = (phase) => {
  const isDevServer = phase === PHASE_DEVELOPMENT_SERVER;
  return withNextIntl(
    withSentryConfig(
      {
        ...nextConfig,
        ...(isDevServer && {
          async rewrites() {
            return [
              {
                source: "/.well-known/oauth-authorization-server/:path*",
                destination: `${
                  process.env.INTERNAL_URL || "http://localhost:8080"
                }/oauth-provider/metadata`,
              },
              {
                source: "/.well-known/oauth-protected-resource/:path*",
                destination: `${
                  process.env.MCP_INTERNAL_URL || "http://127.0.0.1:8090"
                }/.well-known/oauth-protected-resource/:path*`,
              },
              // A deployment's reverse proxy sends /scim to the API server.
              {
                source: "/scim/:path*",
                destination: `${
                  process.env.INTERNAL_URL || "http://localhost:8080"
                }/scim/:path*`,
              },
              ...(await nextConfig.rewrites()),
            ];
          },
        }),
        reactCompiler:
          !isDevServer || process.env.ENABLE_REACT_COMPILER === "1",
      },
      sentryWebpackPluginOptions
    )
  );
};
