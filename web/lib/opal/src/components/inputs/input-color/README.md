# InputColor

**Import:** `import { InputColor, type InputColorProps } from "@opal/components";`

A hex color field (`#rrggbb`) in the monospace font, with a clear button. The swatch on the left
shows the color and opens a color picker (`react-colorful`).

The field accepts only hex digits, six at most. The `#` is a fixed mark before the field, not
text in it, so the user cannot type, select or delete it, and the caret is always after it. The
value has the `#` when the field holds a digit, and is empty when it holds none. A pasted color
with or without `#` gives the same value.

## Props

| Prop          | Type                      | Default        | Description                                                                |
| ------------- | ------------------------- | -------------- | -------------------------------------------------------------------------- |
| `value`       | `string`                  | —              | Empty, or `#` and up to six hex digits. A color is complete at six digits  |
| `onChange`    | `(value: string) => void` | —              | Gets the next value, already limited to hex digits, from typing or a pick  |
| `placeholder` | `string`                  | —              | A hex color. Also the swatch color while the value is not a complete color |
| `pickerLabel` | `string`                  | "Pick a color" | The picker button's tooltip and name (`OpalStrings.colorPick`)             |
| `disabled`    | `boolean`                 | `false`        | Disables the field and the picker                                          |
| `variant`     | `InputVariants`           | `"primary"`    | As `InputTypeIn`, e.g. `"error"`                                           |

Other `InputTypeIn` props (`ref`, `aria-label`, `data-*`) pass through.

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and `disabledTooltip` apply to
it too.
