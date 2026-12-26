# InputTypeIn

**Import:** `import { InputTypeIn } from "@opal/components";`

A styled text input with an optional leading icon, clear button, and right section slot.
Visual states are driven by a `variant` prop; all border, background, and focus styles live in `styles.css`.

## Props

| Prop            | Type                                | Default     | Description                                                                                                                                                                                               |
| --------------- | ----------------------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `variant`       | `InputVariants`                     | `"primary"` | Visual state                                                                                                                                                                                              |
| `size`          | `"lg" \| "md"`                      | `"lg"`      | Height and text size. `"lg"` is the 36px field. `"md"` is a 28px line with `secondary-body` text and a 12px icon at the line's start, 2px inside its edge, for a field that stands in for a section label (a sidebar section's search) |
| `leftChildren`  | `ReactNode`                         | —           | Content before the text, after the leading icon (e.g. a chosen value shown as a tag)                                                                                                                      |
| `icon`          | `"search" \| IconFunctionComponent` | —           | Leading icon. `"search"` shows the search icon and renders a native `type="search"` field; a component shows that icon (a select's chosen option icon)                                                    |
| `rightChildren` | `ReactNode`                         | —           | Custom content rendered to the right of the input; suppresses the built-in clear button                                                                                                                   |
| `tooltip`       | `string \| RichStr`                 | —           | Shown on hover, in any state                                                                                                                                                                              |
| `loading`       | `boolean`                           | `false`     | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save |
| `clearButton`   | `boolean`                           | `false`     | Show the clear (×) button when the field has a value; suppressed when `rightChildren` is set                                                                                                              |
| `monospace`     | `boolean`                           | `false`     | The value is code or a value to copy (a URL, a command): it shows in `font-secondary-mono`, as `Code` does |
| `open`          | `boolean`                           | `false`     | The list the field opens is open: keeps the focused border while focus is in the list                                                                                                                     |
| `value`         | `string`                            | —           | Controlled value                                                                                                                                                                                          |
| `onChange`      | `ChangeEventHandler`                | —           | Change handler                                                                                                                                                                                            |

`InputTypeIn` also forwards all standard `<input>` attributes (except `disabled` and `readOnly` — use `variant="disabled"` / `variant="readOnly"` instead).

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` sets the
`"disabled"` variant, and its `disabledTooltip` replaces `tooltip` while
disabled.

## Variants

| Value        | Description                                                     |
| ------------ | --------------------------------------------------------------- |
| `"primary"`  | Standard bordered input with hover/focus ring                   |
| `"internal"` | Borderless, transparent — for inputs embedded inside containers |
| `"error"`    | Red border, indicates a validation error                        |
| `"disabled"` | Muted background, not-allowed cursor, non-interactive           |
| `"readOnly"` | Transparent background, light border, muted text (`text-03`) that ends with an ellipsis when too long, non-editable |

## Usage

```tsx
// Basic
<InputTypeIn value={value} onChange={(e) => setValue(e.target.value)} />

// Search
<InputTypeIn icon="search" placeholder="Search..." value={q} onChange={(e) => setQ(e.target.value)} />

// Error state
<InputTypeIn variant="error" value={value} onChange={...} />

// Custom right section (password reveal) — suppresses clear button automatically
<InputTypeIn
  value={password}
  onChange={...}
  rightChildren={<Button icon={SvgEye} onClick={toggle} prominence="tertiary" />}
/>
```
