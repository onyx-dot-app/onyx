# Mobile (React Native + Expo)

Rules for `mobile/`. The web rules do not apply: there is no DOM, styles use NativeWind, routes use
expo-router. Only the design tokens are shared, through `@onyx-ai/shared`. ESLint
(`mobile/eslint.config.js`) enforces the `Text` import, `dark:` variants, built-in colors and
spacing keys. `mobile/eslint-suppressions.json` counts older violations; lower it with
`bunx eslint src --prune-suppressions`.

## UI

- Reuse a mobile component first: `components/ui/*`, the shells in
  `components/{settings,sidebar,auth,chat}`, and `@/icons/*`.
- If only web has the component (Opal or `web/src/refresh-components/`), stop and ask whether to
  port it exactly or to compose existing primitives. Do not build a different lookalike. Match the
  web layout, spacing, color and interaction, and write down each deliberate difference.
- A spacing class number is pixels: `px-24` is 24px. Web `p-6` is also 24px. Translate a web step
  `N` to `N x 4`.
- Screen gutters live in shells (`AuthScreenShell`, `ChatScreen`'s `CenteredContent`). A new
  screen uses a shell and does not hard-code a gutter.
- Icons render as `<Icon as={SvgFoo} size={...} className="text-text-..." />`.
- Prefer `@/components/ui/text-input` for fields.

## Data and navigation

- `apiFetch<T>` from `@/api/client` takes bare paths (`apiFetch("/me")`), because `getBaseUrl()`
  adds `/api`. Only `api/chat/stream.ts` calls `expo/fetch` itself, for a stream of packets.
- TanStack Query keys include `serverUrl` (`@/api/query-keys`). The cache persists to unencrypted
  MMKV, so exclude every key with personal data (chat content, identity) through
  `NON_PERSISTED_KEY_PREFIXES` in `@/query/client.ts`.
- Route groups do not appear in paths. Auth routing is in `components/auth/AuthGate.tsx`. The
  navigation surface is a sidebar overlay, not a tab bar. Use `useGlobalSearchParams` in layouts
  and `useLocalSearchParams` in screens.

## Tests

- Gate with `bun run typecheck`, `bun run lint` and `bunx jest`.
- Import jest globals from `@jest/globals`. Put imports first, then `jest.mock(...)`.
- `jest.mocked()` infers `never` for a generic function such as `apiFetch<T>`. Cast it to a
  `Mock` from `jest-mock`.
- Unit tests import leaf components (`@/components/sidebar/SidebarTab`), not barrels that load
  reanimated.

## Shared package

- `@onyx-ai/shared` holds design tokens and neutral contracts. `/native` is React Native only;
  cross-platform types go in `/contracts`. Chat code stays in `mobile/src/chat/` by decision.
- Mobile consumes the built `dist` of `web/lib/shared`. Rebuild it (`bun run build` there) after
  you edit the package. The mobile `postinstall` hook builds it and links
  `node_modules/@onyx-ai/shared` to `web/lib/shared`. Bun installs a `file:` package as a copy
  made before any install script runs, and Jest and Metro resolve the package by its real path,
  so do not build `dist` in that copy. Installs need lifecycle scripts (no `--ignore-scripts`).
