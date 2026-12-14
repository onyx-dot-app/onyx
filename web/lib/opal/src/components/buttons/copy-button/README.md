# CopyButton

A button that copies text to the clipboard on click. The icon transitions through three states: idle (`SvgCopy`), copied (`SvgCheck`), and error (`SvgAlertTriangle`). `idleIcon` replaces the idle icon; the copied and error icons are fixed.

## Usage

### Icon-only (omit `children`)

```tsx
import { CopyButton } from "@opal/components";

<CopyButton getCopyText={() => apiKey} tooltip="Copy API key" />;
```

### With label (provide `children`)

```tsx
<CopyButton getCopyText={() => shareUrl}>Copy link</CopyButton>
```

### Rich copy (HTML + plain text)

```tsx
<CopyButton
  getCopyContent={() => ({ text: "rich content", html: "<b>rich</b> content" })}
/>
```

## Props

| Prop             | Type                    | Default                               | Description                                                                                                                          |
| ---------------- | ----------------------- | ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------ |
| `getCopyContent` | `() => { text: string; html: string }` | — | Produces rich and plain text in one call. If the clipboard rejects HTML, the button copies plain text. |
| `getCopyText`    | `() => string`          | —                                     | Returns plain text. Use this or `getCopyContent`.                                                                             |
| `getHtmlContent` | `() => string`          | `undefined`                           | Optional HTML alongside `getCopyText`.                              |
| `children`       | `string`                | `undefined`                           | Optional label. When provided the button renders with text; when omitted it is icon-only.                                            |
| `tooltip`        | `string`                | `"Copy"` (icon-only) / none (labeled) | Tooltip text shown on hover. Icon-only buttons default to `"Copy"`; labeled buttons show no tooltip unless one is passed explicitly. |
| `prominence`     | `ButtonProminence`      | `"tertiary"`                          | Visual prominence level.                                                                                                             |
| `size`           | `ContainerSizeVariants` | `"lg"`                                | Size preset.                                                                                                                         |

All other `Button` props (except `icon`, `onClick`, `rightIcon`) are forwarded.

## Notes

- Uses `navigator.clipboard` when available, falls back to `copy-to-clipboard` package.
- The copied and error icons come from the internal copy state. Only the idle icon can change, through `idleIcon`.
- The copied / error state resets after 3 seconds.
