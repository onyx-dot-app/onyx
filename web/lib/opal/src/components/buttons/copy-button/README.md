# CopyButton

A button that copies text to the clipboard on click. The icon transitions through three states: idle (`SvgCopy`), copied (`SvgCheck`), and error (`SvgAlertTriangle`). The icon is not overridable by callers.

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

The click does not reach the button's ancestors, so a copy button inside a clickable card or row does not also trigger it.

## Notes

- Uses `navigator.clipboard` when available, falls back to `copy-to-clipboard` package.
- The icon is always controlled by internal copy state — it cannot be overridden via props.
- The copied / error state resets after 3 seconds.
