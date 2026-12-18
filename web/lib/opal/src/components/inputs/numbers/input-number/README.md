# InputNumber

**Import:** `import { InputNumber, type InputNumberProps } from "@opal/components";`

A number field with chevron stepper buttons and an optional reset-to-default action.
Typing is free: any number can be typed, and leaving the field clamps it to `min`/`max`. For a Formik field, use `InputNumberField` from `@opal/form`, which also flags an out-of-range value while it is typed. Stepping clamps to both bounds. The chrome is the shared `.opal-input`, and the unit shows in `text-02`.
With a negative `min`, the value can be typed with a leading minus sign.

## Props

| Prop            | Type                              | Default     | Description                                                                                                                                                                                               |
| --------------- | --------------------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `value`         | `number \| null`                  | —           | Controlled value                                                                                                                                                                                          |
| `onChange`      | `(value: number \| null) => void` | —           | Fires on each valid keystroke, on blur and Enter, and on a stepper or reset click                                                                                                                         |
| `onCommit`      | `(value: number \| null) => void` | —           | Fires with the settled value on blur, Enter, and a stepper or reset click. Use it to save.                                                                                                                |
| `min` / `max`   | `number`                          | —           | Bounds: the steppers and blur clamp to them                                                                                                                                                               |
| `step`          | `number`                          | `1`         | Stepper increment                                                                                                                                                                                         |
| `decimalPlaces` | `number`                          | `0`         | Allowed precision                                                                                                                                                                                         |
| `defaultValue`  | `number`                          | —           | Target of the reset action                                                                                                                                                                                |
| `showReset`     | `boolean`                         | `false`     | Shows the reset button                                                                                                                                                                                    |
| `variant`       | input variant union               | `"primary"` | Chrome variant (`data-variant` CSS)                                                                                                                                                                       |
| `disabled`      | `boolean`                         | `false`     | Disables input and steppers                                                                                                                                                                               |
| `tooltip`       | `string \| RichStr`               | —           | Shown on hover, in any state                                                                                                                                                                              |
| `loading`       | `boolean`                         | `false`     | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save |
| `placeholder`   | `string`                          | —           | Shown while the field is empty                                                                                                                                                                            |
| `suffix`        | `string`                          | —           | Unit text after the value                                                                                                                                                                                 |
| `valueSuffix`   | `string \| RichStr`               | —           | Muted text right against the value (the `K` of `100K`). Hidden while the field is empty.                                                                                                                  |
| `id`            | `string`                          | —           | Input id, for `<label htmlFor>`                                                                                                                                                                           |
| `allowEmpty`    | `boolean`                         | `true`      | When false, a blank field settles to `defaultValue` (or its last value) instead of `null`                                                                                                                 |
| `nullOnClear`   | `boolean`                         | `false`     | With `allowEmpty`, fires `onChange(null)` as soon as the field is cleared, not on blur. For a field another control reacts to while the user types                                                        |
| `plain`         | `boolean`                         | `false`     | A plain type-in field: no steppers, the value in mono, the unit in `text-02`                                                                                                                              |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` sets the
`"disabled"` variant, and its `disabledTooltip` replaces `tooltip` while
disabled.
