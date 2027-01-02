# InputTextArea

**Import:** `import { InputTextArea, type InputTextAreaProps } from "@opal/components";`

Multiline text field on the shared `.opal-input` chrome. Accepts standard textarea attributes except `disabled` and `readOnly` (use the matching `variant`), `className`, and `style`.

## Props

| Prop           | Type                | Default     | Description                                                                                                                                                                                               |
| -------------- | ------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `variant`      | `InputVariants`     | `"primary"` | Wrapper chrome variant                                                                                                                                                                                    |
| `tooltip`      | `string \| RichStr` | —           | Shown on hover, in any state                                                                                                                                                                              |
| `loading`      | `boolean`           | `false`     | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save |
| `rows`         | `number`            | `4`         | Initial rows and the `autoResize` minimum. The field has a 48px min-height floor, so values below 2 rows render at the floor                                                                              |
| `autoResize`   | `boolean`           | `false`     | Grow with content between `rows` and `maxRows`, disables manual resizing                                                                                                                                  |
| `maxRows`      | `number`            | —           | Row cap for `autoResize`, content beyond it scrolls                                                                                                                                                       |
| `resizable`    | `boolean`           | `true`      | Manual vertical resize handle, ignored with `autoResize`                                                                                                                                                  |
| `rightSection` | `ReactNode`         | —           | Slot over the top-right corner of the field; the text keeps clear of it                                                                                                                                                          |
| `mono`         | `boolean`           | `false`     | Monospace text (`font-main-ui-mono`), for code or queries                                                                                                                                                 |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` sets the
`"disabled"` variant, and its `disabledTooltip` replaces `tooltip` while
disabled.

## Usage

```tsx
<InputTextArea
  value={value}
  onChange={(event) => setValue(event.target.value)}
  placeholder="Enter a description…"
  autoResize
  rows={2}
  maxRows={8}
/>
```

The Figma Input family has no dedicated textarea component.
