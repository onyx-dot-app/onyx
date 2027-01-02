# Frontend

Rules for `web/` and `desktop/`. oxlint (`web/.oxlintrc.json`, plugins in `web/tools/oxlint/`)
enforces imports, raw elements, icons, layout, class names, colors, navigation, user-facing
strings and test timing, and each message gives the fix. A baseline in `.oxlintrc.json` lists the
files that broke a rule when it landed. Remove a file once it is clean. Never add one.

## Components

- Pick components in this order: `@opal/*` (`web/lib/opal/src/`), then
  `web/src/refresh-components/`, then `web/src/sections/` and `web/src/layouts/`. Each Opal
  component has a `README.md` beside it. Read it instead of guessing props. Migrate a file off a
  replaced refresh component when you edit it.
- Settings pages use `SettingsLayouts.{Root,Header,Body}`. Icon, title and description use
  `Content` or `ContentAction`. Empty states and error pages use `IllustrationContent`.
- Text that stands on its own line sets `as="p"` on `Text`. Text cut with a tooltip sets
  `maxLines` and `overflowTooltip`.
- A prop rendered as visible text (`title`, `description`, `label`) has the type
  `string | RichStr` and renders through `Text`. Callers opt in to markdown with `markdown()`.
- A prop typed `SizeVariants` (or a subset) defaults to `"md"`.
- App code does not use `@opal/core` primitives (`Surface`, `Container`, `Border`, `Disabled`). Hover-reveal uses
  `Hoverable`. A hand-written one adds `no-hover:opacity-100` for touch devices.
- Use a component's `padding` prop before you wrap it in a `<div>`. If it has none, add one.
  For different sides, `Section` takes `padding` in CSS order: `padding={[y, x]}` or
  `padding={[top, right, bottom, left]}`.
- An input sits 1rem from its container edge, built from two 0.5rem steps: the container gives
  0.5rem (`Modal.Body padding={2}`), and a naked input adds 0.5rem with `InputPadder`
  (`InputDivider` between naked groups). Inputs grouped in a borderless `<Card padding={2}>` use
  their own padding and no `InputPadder`.
- The action buttons of a `SelectCard` are the buttons at its top right. Each one aligns with the
  card's title: a default-size `Button` at the top of `ContentAction`'s `rightChildren`. A button
  that does what a click on the card does sets `tabIndex={-1}`, so the card is the tab stop. A
  button that does something else does not set `tabIndex`.
- Call `window.open("about:blank")` in the event handler, then set its `location` after the
  `await`. Popup blockers and the desktop app block a `window.open` after an `await`. For a provider
  sign-in, use `launchOAuth` or `handOffSignIn` (`web/src/lib/oauth/launch.ts`), so the desktop
  app opens it in the system browser.
- Fetch with `useSWR` in the component that needs the data, with a loader while pending.
- Type a backend request or response with the generated types in `@onyx-ai/shared/api`
  (`web/lib/shared/README.md`). Do not write a type for a backend model by hand.
- Props interfaces live in the component file. Shared types go in a co-located `types.ts`.
  Rename an `interfaces.ts` when you touch it.
- Feature hooks go in `web/src/lib/<feature>/hooks.ts`. UI hooks with no app knowledge go in Opal.
- Use logical properties (`ms-`, `pe-`, `start-`) for new styles.
- Production builds run the React Compiler and `next dev` does not. Set `ENABLE_REACT_COMPILER=1`
  to check compiled behavior.

## i18n

- `web/src/i18n/messages/en.json` is the source of truth. When you add or change a key, add a
  translation to every other locale file. `types:check`, `src/i18n/__tests__/catalog.test.ts` and
  the `i18n-copy-changes` hook check the keys, the ICU shape and changed copy.
- Keys are stable: `<namespace>.<section>.<element>.<role>` in camelCase. New wording keeps the key.
- Use ICU for arguments and plurals. Do not join translated fragments.
- English setting titles (field labels, section and card titles) use title case. Placeholders,
  descriptions, messages and errors use sentence case. A placeholder prompts the action and does
  not repeat the title.
- A string that an Opal component renders by itself goes through `OpalStrings`: add a typed key
  and English default in `web/lib/opal/src/strings.tsx`, read it with `useOpalStrings()`, map it
  in `web/src/i18n/OpalStringsBridge.tsx`, and add `opal.<component>.<name>` to every locale.
  Opal does not import next-intl.

## Tests

- Component tests: `web/tests/README.md`. Playwright rules: `web/tests/e2e/README.md`.
- Run the Jest tests that your change reaches: `cd web && bunx jest --findRelatedTests <files>`.
  CI runs the full suite. This does not find the tests that a change to `jest.config.js` or
  `tests/setup/` reaches, so run the full suite after one.
- When tests outside your change time out, compare `uptime` with `getconf _NPROCESSORS_ONLN`. If the load is higher
  than the CPU count, wait for it to drop. Do not run the full suite again under that load.
- Craft keeps one test file per source file.
- Run a Playwright spec with `cd web && bun run playwright <TEST_NAME>`, not `bunx` or `npx`.
- After you remove `any` types, casts or non-null assertions, raise the type-coverage floors with
  `ods type-coverage typescript --update`.
