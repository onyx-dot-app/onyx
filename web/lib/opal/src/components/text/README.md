# Text

**Import:** `import { Text, type TextProps, type TextFont, type TextColor } from "@opal/components";`

A styled text component with string-enum props for font preset and color selection. Supports
inline markdown rendering via `RichStr` — pass `markdown("*bold* text")` as children to enable.

## Props

| Prop           | Type                                                                                                          | Default          | Description                                                                                                           |
| -------------- | ------------------------------------------------------------------------------------------------------------- | ---------------- | --------------------------------------------------------------------------------------------------------------------- |
| `font`         | `TextFont`                                                                                                    | `"main-ui-body"` | Font preset (size, weight, line-height)                                                                               |
| `color`        | `TextColor`                                                                                                   | `"text-04"`      | Text color                                                                                                            |
| `as`           | `"p" \| "div" \| "span" \| "li" \| "h1" \| "h2" \| "h3"`                                                               | `"span"`         | HTML tag to render                                                                                                    |
| `wordWrap`     | `"whitespace-nowrap" \| "whitespace-pre-wrap" \| "wrap-normal" \| "wrap-break-word" \| "wrap-anywhere" \| "break-all" \| "break-keep"` | —                | How a run of characters with nowhere to wrap behaves; unset leaves normal CSS wrapping                                |
| `textPosition` | `"text-start" \| "text-center" \| "text-end" \| "text-justify"`                                               | —                | How the text sits within its own box; logical, so it follows reading direction. Only offered when `as` is a block tag |
| `maxLines`     | `number`                                                                                                      | —                | Truncate to N lines with an ellipsis (`1` = single-line truncate; `2+` = `-webkit-line-clamp`). It only clamps        |
| `overflowTooltip` | `boolean` | `false` | With `maxLines`: on hover, show the full text in a tooltip while the clamp cuts it. Needs string or `RichStr` children |
| `tooltip` | `string \| RichStr` | — | A tooltip on every hover. It replaces the overflow tooltip, so a cut text shows only this |
| `children`     | `string \| RichStr \| RichNodes`                                                                              | —                | Plain string, `markdown()` for inline markdown, or `richNodes()` for inline React nodes                               |

> **No `className` or `style`.** `Text` strips both (its props extend `WithoutStyles`); every
> aspect of its appearance is driven by `font`, `color`, `wordWrap`, `textPosition`, and `maxLines`. For layout
> concerns (margin, flex, width, and where the element itself sits) wrap `Text` in a container or move the utility class
> to the parent — don't reach for `className`. All other HTML attributes (`id`, `onClick`,
> `title`, `aria-*`, `data-*`) pass straight through to the rendered element.

### `TextFont`

| Value                     | Size | Weight | Line-height |
| ------------------------- | ---- | ------ | ----------- |
| `"heading-hero"`          | 32px | 500    | 48px        |
| `"heading-headline"`      | 24px | 600    | 36px        |
| `"heading-section"`       | 18px | 600    | 28px        |
| `"heading-section-muted"` | 18px | 500    | 28px        |
| `"main-content-body"`     | 16px | 450    | 24px        |
| `"main-content-emphasis"` | 16px | 700    | 24px        |
| `"main-content-muted"`    | 16px | 400    | 24px        |
| `"main-content-mono"`     | 16px | 400    | 24px        |
| `"main-ui-body"`          | 14px | 500    | 20px        |
| `"main-ui-muted"`         | 14px | 400    | 20px        |
| `"main-ui-action"`        | 14px | 600    | 20px        |
| `"main-ui-mono"`          | 14px | 400    | 20px        |
| `"secondary-body"`        | 12px | 400    | 16px        |
| `"secondary-action"`      | 12px | 600    | 16px        |
| `"secondary-mono"`        | 12px | 400    | 16px        |
| `"figure-small-label"`    | 10px | 700    | 12px        |
| `"figure-small-value"`    | 10px | 400    | 12px        |
| `"figure-keystroke"`      | 12px | 400    | 16px        |

### `TextColor`

Default: `"text-04"`. Within each numbered scale, `05` is the strongest/most prominent and lower
numbers are progressively fainter.

| Group              | Values                                                           | When to use                                                                                       |
| ------------------ | ---------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| Primary            | `text-01`, `text-02`, `text-03`, `text-04`, `text-05`            | Default text on standard light surfaces — `05` for emphasis, `01` for the faintest metadata       |
| Inverted           | `text-inverted-01` … `text-inverted-05`                          | Text on dark or colored surfaces; flips with theme (light in light mode, dark in dark mode)       |
| Fixed light / dark | `text-light-03`, `text-light-05`, `text-dark-03`, `text-dark-05` | A fixed light or dark text color that does **not** flip with the theme                            |
| Status — error     | `status-error-01`, `status-error-02`, `status-error-05`          | Error / destructive messaging (e.g. validation errors)                                            |
| Status — success   | `status-success-01`, `status-success-02`, `status-success-05`    | Success / confirmation messaging                                                                  |
| Status — warning   | `status-warning-05`                                              | Warnings that need attention without reading as an error                                          |
| Theme — amber      | `theme-amber-05`                                                 | The paused state, plus legacy warnings not yet moved to `status-warning-05`                       |
| Special            | `inherit`                                                        | Inherit the surrounding text color (no color class applied) — useful when a parent sets the color |

## Tooltips

`Text` owns at most one tooltip. Do not wrap it in `Tooltip` while it has one: the two triggers
nest, and the outer tooltip can fail to open.

- `maxLines` only clamps. Add `overflowTooltip` to show the full text on hover while it is cut.
  Text that fits gets no tooltip.
- `tooltip` shows on every hover. It replaces the overflow tooltip.
- Overflow is measured with `useOverflow`, so it updates when the text's box resizes or a webfont
  loads. A one-line clamp needs a block box: render the text as a flex item or with a block `as`.
- Plain text, without either prop, renders no tooltip and runs no hooks.

```tsx
<Text font="main-ui-body" as="p" maxLines={1} overflowTooltip>
  {message}
</Text>

<Text font="secondary-body" tooltip="Your organization admin requires this">
  Required
</Text>
```

## Usage Examples

```tsx
import { Text } from "@opal/components";

// Basic
<Text font="main-ui-body" color="text-03">
  Hello world
</Text>

// Heading
<Text font="heading-headline" color="text-05" as="h2">
  Page Title
</Text>

// Inverted (for dark backgrounds)
<Text font="main-ui-body" color="text-inverted-05">
  Light text on dark
</Text>

// As paragraph
<Text font="main-content-body" color="text-03" as="p">
  A full paragraph of text.
</Text>
```

## Inline Markdown via `RichStr`

Inline markdown is opt-in via the `markdown()` function, which returns a `RichStr`. When `Text`
receives a `RichStr` as children, it parses the inner string as inline markdown. Plain strings
are rendered as-is — no parsing, no surprises. `Text` does not accept arbitrary JSX as children;
every non-string child must be branded via `markdown()` or `richNodes()`.

```tsx
import { Text } from "@opal/components";
import { markdown } from "@opal/utils";

// Inline markdown — bold, italic, links, code, strikethrough
<Text font="main-ui-body" color="text-05">
  {markdown("*Hello*, **world**! Visit [Onyx](https://onyx.app) and run `onyx start`.")}
</Text>

// Plain string — no markdown parsing
<Text font="main-ui-body" color="text-03">
  This *stays* as-is, no formatting applied.
</Text>
```

Supported syntax: `**bold**`, `*italic*`, `` `code` ``, `[link](url)`, `~~strikethrough~~`, `\n` (newline → `<br />`).

Markdown rendering uses `react-markdown` internally, restricted to inline elements only.
`http(s)` links open in a new tab; `mailto:` and `tel:` links open natively. Inline code
inherits the parent font size and switches to the monospace family. It renders as an LTR
isolate (`dir="ltr"`), so a path in right-to-left text cannot reorder the words around it.

Newlines (`\n`) are converted to `<br />` elements that inherit the parent's line-height,
so line spacing is proportional to the font size. For full block-level markdown (code blocks,
headings, lists), use `MinimalMarkdown` instead.

### Using `RichStr` in component props

Components that want to support optional markdown in their text props should accept
`string | RichStr`:

```tsx
import type { RichStr } from "@opal/types";

interface MyComponentProps {
  title: string | RichStr;
  description?: string | RichStr;
}
```

This avoids API coloring — no `markdown` boolean needs to be threaded through intermediate
components. The decision to use markdown lives at the call site.

## Inline React nodes via `RichNodes`

Some sentences must embed an inline _component_ — most often i18n rich text, where a translated
sentence wraps part of itself in a link or button (next-intl `t.rich`). Markdown cannot express
an element with an event handler, so for this case `richNodes()` brands a `ReactNode` as
deliberate `Text` children:

```tsx
import { Text } from "@opal/components";
import { richNodes } from "@opal/utils";

<Text font="main-ui-body" color="text-04">
  {richNodes(
    t.rich("waitingOnVerification.helpPrompt.text", {
      link: (chunks) => (
        <RequestNewVerificationEmail email={email}>
          {chunks}
        </RequestNewVerificationEmail>
      ),
    })
  )}
</Text>;
```

The nodes render verbatim and inherit the `font` and `color` presets. The brand keeps the same
discipline as `RichStr`: naked JSX children stay a type error, and the opt-in is visible and
greppable at the call site.

Rules of thumb:

- Prefer a plain string; use `markdown()` when the formatting is static (bold, code, plain
  links); use `richNodes()` only when a real component must sit mid-sentence.
- Keep the content inline (spans, links, buttons) — never layout JSX.
- `RichNodes` is accepted **only** by `Text` and `TextButton` children. Props typed `string | RichStr`
  (`title`, `description`, `tooltip`, …) must stay plain-string-derivable for truncation and
  aria labels, so do not widen them.

## Block markdown via `CompactMarkdown`

`CompactMarkdown` renders sanitized block markdown (paragraphs, lists, tables, code) at compact
sizes. Its `components` prop overrides the renderer of one element. `MarkdownLink` is the
default link renderer: an app path or anchor goes through the router, and an `http(s)` URL
opens in a new tab. An `a` override can return `<MarkdownLink {...props} />` for the links it
does not handle itself.
