# MessageCard

**Import:** `import { MessageCard } from "@opal/components";`

A styled card for displaying messages, alerts, or status notifications. Uses `Content` internally
for consistent title/description/icon layout. Built on `Card`, which owns the surface — each variant maps to a `CardColor`, a border color, and an icon. Supports 7 variants — `default`, `info`, `success`, `warning`, `pending`, `queued`, `error` — with corresponding background
and border colors.

## Padding

The card's 1px border counts as part of `innerPadding`: the inner padding is its value less 1px, so the content is on the spacing grid. With `outerPadding={1}` and `innerPadding={2}`, the icon's glyph is 0.875rem from the card's outer edge.

Both paddings move together. A card inside a modal, popover or toast uses `outerPadding={1}` and `innerPadding={1}`. A card directly on a page uses the defaults, 2 and 2.

## Props

| Prop             | Type                                                                                | Default     | Description                                                                                         |
| ---------------- | ----------------------------------------------------------------------------------- | ----------- | --------------------------------------------------------------------------------------------------- |
| `variant`        | `"default" \| "info" \| "success" \| "warning" \| "pending" \| "queued" \| "error"` | `"default"` | Visual variant (controls background, border, and icon)                                              |
| `role`           | `"alert" \| "status"`                                                              | —           | `"alert"` makes screen readers announce the message when it shows.                                  |
| `icon`           | `IconFunctionComponent`                                                             | per variant | Override the default variant icon                                                                   |
| `title`          | `string \| RichStr`                                                                 | —           | Main title text                                                                                     |
| `description`    | `string \| RichStr`                                                                 | —           | Description below the title                                                                         |
| `outerPadding`   | `1 \| 2`                                                                            | `2`         | Padding around the outer card, as a spacing step (`N / 4` rem). Narrowed to two densities.          |
| `innerPadding`   | `1 \| 2`                                                                            | `2`         | Padding around the header Content area, as a spacing step (`N / 4` rem). Narrowed to two densities. |
| `contentPadding` | `0 \| 0.5 \| 1 \| 2`                                                                | `0`         | Padding of the `ContentAction` itself, inside `innerPadding`, as a spacing step.                    |
| `center`         | `boolean`                                                                           | `false`     | Centers the title and `rightChildren` on the row, as `ContentAction`'s `center` does.               |
| `shadow`         | `ShadowVariants`                                                                    | `"none"`    | Drop-shadow depth of the card, passed to `Card` (`"none"`, `"sm"`, `"md"`, `"lg"`).                 |
| `bottomChildren` | `ReactNode`                                                                         | —           | Content below a divider, under the main content                                                     |
| `rightChildren`  | `ReactNode`                                                                         | —           | Content on the right side. Mutually exclusive with `onClose`.                                       |
| `onClose`        | `() => void`                                                                        | —           | Close button callback. When omitted, no close button is rendered.                                   |

## Usage

```tsx
import { MessageCard } from "@opal/components";

// Simple info message
<MessageCard
  variant="info"
  title="Heads up"
  description="Changes apply to newly indexed documents only."
/>

// Warning with bottom content
<MessageCard
  variant="warning"
  title="Re-indexing required"
  description="Toggle this setting to re-index all documents."
  bottomChildren={<Button>Re-index Now</Button>}
/>

// Error state
<MessageCard
  variant="error"
  title="Connection failed"
  description="Unable to reach the embedding model server."
/>
```
