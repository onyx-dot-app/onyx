# Whitelabelling and Theme

> The admin-set branding layer: application name, logo, greeting, header, footer
> and login text, first-visit notice, consent screen and help link, stored as one
> key-value blob per tenant plus two logo files. The read routes need no login,
> because the login page needs the branding before any user is known.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** EE writes the settings and hosts the admin page. CE frontend code
(`useSettings`, `Logo`) reads and renders them, and treats a missing EE route as
"no branding".

---

## User experience

- **An admin** opens Appearance & Theming (`/admin/theme`). The admin sets the
  application name, uploads a logo, and chooses logo only, name only, or both.
  The admin writes greeting, header, footer and login text, and sets up a
  first-visit notice or a consent screen. On the Enterprise tier the admin can
  also add a custom help link, set the theme (base color, accent color
  and contrast) and allow users to set their own colors.
  After a save, the change shows without a deploy, for signed-in users and on the login page. The customer guide is
  `documentation/admins/advanced_configs/white_labeling.mdx`.
- **A user** on an Enterprise workspace sets their own base color, accent
  color and contrast in Settings &gt; Appearance &gt; Colors, but only when
  the admin turned on Personal Theme Colors on the theme page
  (`allow_user_theme_colors`, off by default). An empty color, or a contrast
  the user has not moved, follows the workspace theme. Reset clears all
  three. Below Enterprise, or with the switch off, the section does not show,
  `PATCH /user/theme-colors` rejects a change, and the saved colors stay
  stored but do not apply.
- **A bad logo upload fails with a clear error:** a file over 5 MB, a file that
  is not a real PNG or JPEG, or an image that is too large in pixels.
- **A visitor** on a workspace with no branding sees the stock Onyx logo and
  the name "Onyx". Every field falls back to a default. Nothing shows broken.
- **"Powered by Onyx"** is not an admin setting. An operator hides it with the
  `HIDE_ONYX_BRANDING` env var. It works only on the Enterprise tier.
- **A CE workspace** has no theme page. A visit to `/admin/theme` redirects to
  the app with a message. The backend holds the admin settings API, with the
  custom analytics script and SCIM token routes under it, at the Enterprise
  tier ([[editions-and-gating]]). A lower tier gets a "requires the plan"
  error.
- **The banner API is not tier-gated.** The banner editor is on the theme page,
  but a CE admin can set a banner through the API ([[notifications]]).

---

## Scope

This component owns the enterprise settings record, its store and its public
and admin routes, the logo upload and serving rules, the custom analytics
script (upload needs the `CUSTOM_ANALYTICS_SECRET_KEY` value; the frontend
injects it into every page), the theme admin page, and the render path through
`useSettings` and `Logo`.

Its neighbours own:
- [[notifications]]: the system announcement banner. The theme page edits it,
  but it is a separate resource (`/api/admin/banner`) delivered as a
  notification.
- [[auth-and-identity]]: the SCIM token routes and the `refresh-token` route.
  Both sit on this component's routers, but they are identity features.
- [[file-store-and-user-files]]: the store that holds the logo bytes.
- [[editions-and-gating]]: the EE route rewrite and tier checks in general.
- [[billing]]: the Community downgrade that calls `reset_settings`.

---

## Architecture

**Storage.** `ee/onyx/server/enterprise_settings/store.py` keeps the settings
as one blob under `KV_ENTERPRISE_SETTINGS_KEY` in the tenant's key-value store.
The logo and logotype are file-store files with fixed ids, `__logo__` and
`__logotype__`. `reset_settings` restores stock branding and removes the
analytics script and both logos. `ee/onyx/server/seeding.py:seed_db` can also
write the settings, the nav items and the logo from `ENV_SEED_CONFIGURATION`.

**Write path.** `web/src/app/ee/admin/theme/page.tsx` uploads a new logo first
(`PUT /admin/enterprise-settings/logo`). It then sends the whole settings
object, merged with the stored values, to `admin_ee_put_settings`. Banner
changes go to the banner API in the same submit.

**Read path.** `useSettings` fetches `/api/enterprise-settings` through SWR. It
derives `appName` (blank means "Onyx") and `logoUrl`, which is set only when
`use_custom_logo` is true. `Logo` renders the stock mark when `logoUrl` is
null. An auth page gets the first answer in the document
(`web/src/lib/settings/svcSS.ts:fetchAuthPageFallbackSS`), so the server renders
it with the branding. Other pages render in the browser. Layouts that need
branding in the first HTML call `web/src/lib/app/svcSS.ts:fetchAppName`, which
delegates to `web/src/lib/settings/svcSS.ts:fetchEnterpriseSettingsSS`, or call
that helper directly.
Backend email and usage-report code reads `load_runtime_settings`, which fills
in the default application name. Emails take their branding from
`onyx/server/features/email_layout/branding.py:load_branding`: the Onyx wordmark
(`backend/static/images/email-logo-light.png` and `-dark.png`, rendered from the
Opal logo components by `web/tools/email-logos.tsx`) unless the workspace set
its own name or `use_custom_logo`, in which case the email shows the uploaded
logo, or the Onyx mark, fitted to a 200 by 40 box with the name beside it.
The magic link and the lifecycle emails can go where no workspace is read, so
they pass `signed_out=True`: on multi-tenant they always carry the wordmark,
and on single-tenant they follow the workspace branding as above.
The playground sales lead goes to the sales inbox, and the licence expiry email
is about the Onyx license, so both use `onyx_branding()` and always carry the
wordmark.

**Admin page gating.** `web/src/proxy.ts:EE_ROUTES` always rewrites
`/admin/theme` to `/ee/admin/theme`. `web/src/app/ee/layout.tsx` gates the page
on `ee_features_enabled`. There is no CE copy of the page.

**False lead.** `createLogoIcon` in `web/src/components/icons/icons.tsx` builds
static connector and service icons. It does not render the uploaded logo.
`web/src/lib/app/components/Logo.tsx:Logo` renders it as a plain `<img>`.

**Branding cases.** The custom logo and the custom name are independent
overrides: the logo replaces the stock mark, the name replaces the stock
wordmark, and each falls back on its own. A custom name adds the "Powered by"
line unless `hide_onyx_branding` is set. The
display style can then leave out the logo or the name. Three places implement
this and must agree: the sidebars, which all render `BrandedSidebarHeader` with
`web/src/lib/app/components/Logo.tsx:SidebarLogoMark` and `SidebarWordmark` (split so
the name can fade on fold); `FoldableLogo`, used outside the sidebars (e.g. the
welcome and auth pages); and the theme page's preview
(`web/src/app/ee/admin/theme/Preview.tsx`).

---

## Contracts and traps

1. `read-routes-public` **The read routes are public by design.**
   `GET /enterprise-settings`, the logo routes and the analytics script route
   take no auth, because pre-login pages need them. The `EnterpriseSettings`
   docstring forbids anything sensitive in the blob. A new field is public the
   moment it is added. On cloud,
   `ee/onyx/server/enterprise_settings/api.py:ee_fetch_settings` refuses a request that has
   no resolved tenant, and `fetch_custom_analytics_script` returns nothing.
2. `logo-inert-raster` **The logo stays an inert raster.**
   `ee/onyx/server/enterprise_settings/store.py:upload_logo` accepts only PNG
   and JPEG, checked by content in `sniff_logo_mime_type`, not
   by extension alone. The logo is served without auth from the app origin, so
   an SVG or HTML body would run as script there.
   `ee/onyx/server/enterprise_settings/api.py:_logo_response` also clamps
   the served type through `resolve_inline_disposition`. Keep both sides
   raster-only.
3. `logo-size-bounds` **Keep both size bounds and the decode check.**
   `ee/onyx/server/enterprise_settings/store.py:MAX_LOGO_SIZE_BYTES` caps the
   bytes read (`utils/file.py:read_upload_within_limit`).
   `utils/file.py:MAX_UPLOAD_IMAGE_PIXELS`, shared with the profile photo
   upload, caps the decoded size, checked from the header before a full decode, because a small
   compressed file can decode to a huge bitmap.
   `server/runtime/onyx_runtime.py:OnyxRuntime.get_emailable_logo` decodes the
   stored logo with Pillow each time an email is sent, so a body that only has
   PNG magic bytes, or a huge bitmap, fails or stalls email delivery.
   `sniff_logo_mime_type` therefore also runs `verify()`.
4. `write-tier-per-route` **Tier checks on the write path are per route, except
   the help link and theme colors.** `ee/onyx/server/middleware/tier_gate.py:tier_gate_middleware`
   holds the `/admin/enterprise-settings` routes, logo upload included, at
   `Tier.ENTERPRISE` (`ee/onyx/configs/license_enforcement_config.py:PATH_PREFIX_MIN_TIER`,
   longest prefix wins). Inside that
   route, only the help link and theme have a field check:
   `admin_ee_put_settings` refuses a change to `custom_help_link_url`,
   `custom_help_link_label` or a `THEME_FIELDS` field below
   `Tier.ENTERPRISE`. If the UI disables another field by tier, add the same
   check here, or the API will accept it. The user's own colors save through
   `PATCH /user/theme-colors` (`onyx/server/manage/users.py`), which makes the
   same check against the user's saved values.
5. `clamp-on-load` **Over-long stored strings are trimmed on load, not
   rejected.**
   `ee/onyx/server/enterprise_settings/store.py:_clamp_appearance_fields` trims each field to
   `APPEARANCE_FIELD_MAX_LENGTHS`. Without it, lowering a cap makes the public
   settings route fail for every caller, and the admin page cannot open to fix
   it. Stored blobs written under an older, higher cap survive a deploy that
   lowers it.
6. `char-limits-both-sides` **The length caps exist on both sides.**
   `CHAR_LIMITS` in the theme page repeats `APPEARANCE_FIELD_MAX_LENGTHS`.
   `backend/tests/unit/onyx/server/test_appearance_char_limits.py` keeps them
   equal, but only for the fields in its own `BACKEND_LIMITS`. A new capped
   field needs both entries and a `BACKEND_LIMITS` entry.
7. `save-sends-whole-object` **The save sends the whole object.**
   `PUT /admin/enterprise-settings` replaces the blob. The page merges the
   stored values into the request and passes `custom_nav_items`,
   `use_custom_logotype` and `two_lines_for_chat_header` through, because the
   page has no control for them. A change that drops a field from the
   payload erases values that seeding or a direct API call set.
8. `ee-layout-fails-open` **The `/ee` layout fails open.** If the settings
   fetch throws, the layout renders the page. When `ee_features_enabled` is
   false and the app is not in `gated_access`, it renders `EEFeatureRedirect`.
   A page under `web/src/app/ee/admin/` that is not in `EE_ROUTES` is reachable
   only at `/ee/admin/...`.
9. `logo-url-cache-buster` **The logo URL never changes; only its query string
   does.** `web/src/lib/settings/hooks.ts:useSettings` adds `?v=<logoBuster>`, a new timestamp for each new
   settings object, to beat the browser cache after an upload. The SWR
   `compare` uses reference equality so that `mutate()` always makes a new
   buster. The buster is kept per settings object for all callers, not per
   hook call: a per-call timestamp gives every component that mounts later a
   new URL, so the logo downloads again and flashes. The logo route sends `Cache-Control: no-cache`, and the logotype
   route sends none.
10. `ce-404-no-branding` **A CE backend returns 404 for the enterprise settings
    route.** `useSettings` treats that 404 as "no branding" and does not retry.
    Do not turn it into an error state.
11. `theme-colors-override-tokens` **The theme overrides CSS tokens at runtime.**
    `web/src/lib/settings/themeColors.ts:themeColorsCss` builds a page color
    per mode from the base color in OKLab (a light base shows as picked in
    light mode, a dark base in dark mode, and the other mode mirrors the
    lightness and keeps the hue). Contrast sets the text color so chat text (text-04, painted) is 7:1 at 0
    to the most the page allows at 100. Page and text rebuild the neutral
    primitives (`grey`, `tint`, `alpha-grey`, `onyx-ink`, `onyx-chrome`)
    that every background, border and text token resolves through, separately
    in the light and dark blocks. The accent sets `--theme-primary-*`,
    `--action-selection-*` and `--action-text-link-05`, shifted per mode to
    stay readable. The user's own colors replace the workspace's field by
    field (`mergeThemeColors`). The root layout renders the CSS from
    `fetchEnterpriseSettingsSS` and the appearance cookie (which carries the
    user's colors) so the first paint has it, then `AppThemeColors` follows
    `useSettings` and `/me`. The theme page and the user's Colors section
    render their unsaved values over the whole page as a preview. Text on a primary fill
    must use `theme-primary-foreground`, not `text-inverted-05`, or it loses
    contrast on a light accent. The CSS is built only from parsed hex and a
    clamped number, never from the stored string, because the settings route
    is public.

---

## Dependencies

- [[editions-and-gating]]: the EE router, the `/ee` rewrite, and `tier_at_least`.
- [[file-store-and-user-files]]: logo storage.
- [[multi-tenancy]]: the key-value store and file ids are tenant-scoped.
- [[billing]]: the license tier, and the downgrade that resets branding.

---

## Recipes

- `add-branding-field` **Add a branding field.** Copy `custom_login_subtitle`: a capped free-text
  field that the login page reads. Add it to `EnterpriseSettings` and to the
  web `EnterpriseSettings` type in `web/src/lib/settings/types.ts`. If it is
  free text, add a cap to `APPEARANCE_FIELD_MAX_LENGTHS` and `CHAR_LIMITS`
  ([[#char-limits-both-sides]]). Add a control and a submit entry on the theme
  page ([[#save-sends-whole-object]]). Read it through `useSettings`. Add a
  server tier check if the field is tier-gated ([[#write-tier-per-route]]).
  Give it a default, because stored blobs lack the new key. List the current
  fields in the `EnterpriseSettings` model.
- `investigate-logo-missing` **Investigate "my logo does not show".** Check that `use_custom_logo` is true
  in `GET /api/enterprise-settings`, then that `GET
  /api/enterprise-settings/logo` returns an image. A 404 there means no
  `__logo__` file. A stale image after an upload points at the cache buster
  ([[#logo-url-cache-buster]]). On cloud, a pre-login request with no tenant
  gets no branding ([[#read-routes-public]]).

---

## Verification

- Unit: `backend/tests/unit/ee/onyx/server/enterprise_settings/` (logo upload,
  logo serving, store) and the char-limit parity test in
  `backend/tests/unit/onyx/server/`.
- External dependency: `backend/tests/external_dependency_unit/ee/onyx/server/enterprise_settings/`
  for the custom analytics script.
- Playwright: `web/tests/e2e/admin/theme/`. It needs an EE license and does not
  cover logo upload.
- By hand: upload a logo and set a name, then open the login page in a private
  window and confirm both show. Upload an HTML file renamed to `.png` and
  confirm a 400.
