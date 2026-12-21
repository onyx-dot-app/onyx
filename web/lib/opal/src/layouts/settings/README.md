# Settings Layouts

**Import:** `import { SettingsLayouts } from "@opal/layouts";`

Namespaced layout primitives for admin/settings pages. Provides a standardized
structure with a header, centered content container, and body region.

## Components

### Root

Scrollable wrapper that centers content at a configurable max-width. It also
holds the page's state, which `Body` renders. The scroll area is a
[`ShadowDiv`](../../components/shadow-div/README.md): a shadow shows at the
top when the page has scrolled. At the bottom, the
content fades out (a mask) while more content is below.

| Prop            | Type                                     | Default | Description                                                                                                                                                                                              |
| --------------- | ---------------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `width`         | `"sm" \| "md" \| "lg" \| "xl" \| "full"` | `"md"`  | Max-width of the inner content column                                                                                                                                                                    |
| `animateEnter`  | `boolean`                                | `true`  | Animate the body in when the page mounts; `false` renders it at once                                                                                                                                     |
| `loading`       | `boolean`                                | `false` | The body shows the page loader in place of its children. When it turns `false`, the children mount and animate in                                                                                        |
| `error`         | `boolean \| string \| RichStr`           | `false` | The body shows the standard error state in place of its children, titled "{header title} failed to load". A string or `markdown()` is the description; `true` uses a generic one. It wins over `loading` |
| `errorAction`   | `ReactNode`                              | —       | A control under the error state, such as "Try again"                                                                                                                                                     |
| `narrowGutters` | `boolean`                                | `false` | Below 816px of page width, the header and body keep 8px side gutters in place of 16px. The Root becomes the `settings-page` container they query                                                         |
| `fill`          | `boolean`                                | `false` | The body takes the height left under the header, a flex column. With `Tabs` `fill` and a child that grows, such as a `SplitCard` with `grow`, the page fits the window; content taller than that space scrolls the page |

Width presets map to CSS variables defined by the app (`--app-container-*`):
`sm` = 672px, `md` = 872px, `lg` = 992px, `xl` = 1120px, `full` = 100%.

### Header

Page header with icon, title, optional description, and action slots. It
scrolls with the page: no header is sticky.

| Prop                   | Type                      | Default   | Description                                                                                                                                               |
| ---------------------- | ------------------------- | --------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `icon`                 | `IconFunctionComponent`   | —         | Optional page icon                                                                                                                                        |
| `moreIcon1`            | `IconFunctionComponent`   | —         | Second icon in the title's icon row (see `Content`)                                                                                                       |
| `moreIcon2`            | `IconFunctionComponent`   | —         | Third icon in the title's icon row (see `Content`)                                                                                                        |
| `title`                | `string`                  | —         | Page title (required)                                                                                                                                     |
| `description`          | `string`                  | —         | Subtitle below the title                                                                                                                                  |
| `badge`                | `BadgeProps`              | —         | A status beside the title, such as Required or Needs setup                                                                                                |
| `editable`             | `boolean`                 | `false`   | The title can be edited in place (see `Content`)                                                                                                          |
| `onTitleChange`        | `(title: string) => void` | —         | Called when the user commits a title edit                                                                                                                 |
| `onTitleSave`          | `(title: string) => Promise<string \| null>` | — | Saves a title edit with Save and Cancel beside the field: Enter saves, Esc and a click outside cancel, and an error message keeps the field open (see `Content`) |
| `actions`              | `ReactNode[]`             | —         | Controls right of the title, left to right, each with a `key`; top-aligned row with a 0.5rem gap, 1rem from the title block. |
| `children`             | `ReactNode`               | —         | Content below the title row (e.g. search bar, filters)                                                                                                    |
| `cancel`               | `boolean \| string \| () => void` | `false` | Render a secondary Cancel as the first action. `true` goes back within the app, or to `/` from a page not reached within it; a path does the same with that path as the fallback; a function replaces the action |
| `divider`              | `boolean`                 | `false`   | Show a horizontal divider at the bottom of the header                                                                                                     |
| `topSpace` | `boolean` | `true` | The 3.25rem above the title. `false` leaves it out, for a header that a page places itself |
| `stackActionsOnMobile` | `boolean`                 | `false`   | Place actions below the title on a full-width row on narrow screens                                                                                       |
| `back`                 | `{ title, href?, onClick? }` | —      | A link back to the parent page, above the title: a tertiary button with a left arrow, which the header draws. A page sets only the title and where it goes: `href` opens the page through the app's navigation, and `onClick` runs first (`event.preventDefault()` keeps a link from opening). The button sits at the middle of the space above the title, with equal gaps above and below, so the title keeps its place. It starts 0.75rem from the edge, so its text lines up with the title |
| `trail`                | `SettingsTrailItem[]`     | —         | The pages above this one, outermost first, each `{ label, href?, onClick? }`. An `href` opens through the app's navigation at the same scroll; `onClick` runs first, and `event.preventDefault()` keeps the link from opening. The title row becomes `Plugins › GitHub › title`, every part in the `heading-headline` font of the title without a trail: each page is a muted link with a hover state, and the `h1` holds the title alone. The row wraps, and every part breaks a long name to fit. A header with `trail` takes no `icon`, `moreIcon1` or `moreIcon2`; with `editable`, its title is edited in place as `Content` does it |
| `width`                | `"sm" \| "md" \| "lg" \| "xl" \| "full"` | — | Cap the header at a narrower container width, centered inside `Root`. On a `narrowGutters` root, applies only above 53rem so the header stays full-width when the body stacks |

### Body

Content container with consistent padding and vertical spacing. It renders
the state set on `Root`: the error state when `error` is set (the
broken-plug illustration, centred, with the page title and the
description), else the page loader while `loading`, and otherwise its
children, animated in with [`Presence`](../../components/presence/README.md) unless
`animateEnter` is `false`. The header stays still, and reports its title to
`Root` for the error title.

| Prop  | Type      | Default | Description                                         |
| ----- | --------- | ------- | --------------------------------------------------- |
| `gap` | `Spacing` | `8`     | Space between sections, as a spacing step (N/4 rem) |

### Loading

A whole page while it loads: `Root` with `loading`, a `Header`, and an empty
`Body`, so the page loader shows under the page's own title. Use it as a
route's `loading.tsx`.

| Prop          | Type                                     | Default | Description             |
| ------------- | ---------------------------------------- | ------- | ----------------------- |
| `icon`        | `IconFunctionComponent`                  | —       | As on `Header`          |
| `title`       | `string \| RichStr`                      | —       | As on `Header` (required) |
| `description` | `string \| RichStr`                      | —       | As on `Header`          |
| `width`       | `"sm" \| "md" \| "lg" \| "xl" \| "full"` | `"md"`  | As on `Root`            |
| `divider`     | `boolean`                                | `false` | As on `Header`          |
| `actions`     | `ReactNode[]`                            | —       | As on `Header`          |
| `children`    | `ReactNode`                              | —       | As on `Header`          |
| `headerWidth` | `"sm" \| "md" \| "lg" \| "xl" \| "full"` | —       | `Header`'s own `width`  |

```tsx
<SettingsLayouts.Loading
  icon={SvgOnyxOctagon}
  title={t("header.title")}
  description={t("header.description")}
/>
```

## Usage

```tsx
import { SettingsLayouts } from "@opal/layouts";

<SettingsLayouts.Root>
  <SettingsLayouts.Header
    icon={SvgSettings}
    title="Account Settings"
    description="Manage your preferences"
    actions={[
      <Button key="save" onClick={save}>
        Save
      </Button>,
    ]}
  >
    <InputTypeIn placeholder="Search settings..." />
  </SettingsLayouts.Header>

  <SettingsLayouts.Body>
    <Card>Settings content</Card>
  </SettingsLayouts.Body>
</SettingsLayouts.Root>

// With a Cancel action
<SettingsLayouts.Header
  icon={SvgArrow}
  title="Edit Item"
  cancel={() => navigation.go("/admin/items")}
/>
```
