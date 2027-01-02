# InputCheckbox

**Import:** `import { InputCheckbox, type InputCheckboxProps } from "@opal/components";`

A dual-element checkbox with custom styling. Uses a hidden native `<input>` for form state and a visible `<div>` for the visual surface. Supports controlled, uncontrolled, indeterminate, and disabled modes.

## Props

| Prop              | Type                         | Default | Description                                                                                                                                                                           |
| ----------------- | ---------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `checked`         | `boolean`                    | —       | Controlled checked state                                                                                                                                                              |
| `defaultChecked`  | `boolean`                    | `false` | Initial state for uncontrolled mode                                                                                                                                                   |
| `onCheckedChange` | `(checked: boolean) => void` | —       | Called when the checked state changes                                                                                                                                                 |
| `indeterminate`   | `boolean`                    | `false` | Shows a dash instead of a check                                                                                                                                                       |
| `disabled`        | `boolean`                    | `false` | Prevents interaction                                                                                                                                                                  |
| `focusableWhenDisabled` | `boolean` | `false` | Keeps a disabled checkbox in the tab order, so focus shows its reason |
| `interaction`     | `"rest" \| "hover"`          | `"rest"` | `"hover"` shows the hover look without the pointer, such as for a checkbox in selected text |
| `tooltip`         | `string \| RichStr`          | —       | Shown on hover, in any state                                                                                                                                                          |
| `loading`         | `boolean`                    | `false` | Work behind the control is running, such as saving its value: a spinner shows on its start side, and the control stays usable. Use it, not `disabled`, for a control's own short save |
| `className`       | `string`                     | —       | Additional classes for the visual surface                                                                                                                                             |
| `id`              | `string`                     | —       | Passed to the hidden `<input>` for label association                                                                                                                                  |
| `name`            | `string`                     | —       | Form field name                                                                                                                                                                       |

All remaining props are forwarded to the hidden `<input>` element.

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables
the checkbox, and its `disabledTooltip` replaces `tooltip` while disabled.

## Styles

Visual states are driven by `data-*` attributes on the surface element and
defined in `styles.css`:

| Attribute       | Values                                            | Description                                   |
| --------------- | ------------------------------------------------- | --------------------------------------------- |
| `data-state`    | `"unchecked"` \| `"checked"` \| `"indeterminate"` | Current checkbox state                        |
| `data-disabled` | present / absent                                  | Disables interaction and applies muted colors |
| `data-interaction` | `"hover"` / absent                             | Shows the hover colors without the pointer    |

### Color matrix

| State                   | Background                                           | Border                           |
| ----------------------- | ---------------------------------------------------- | -------------------------------- |
| Unchecked               | `background-neutral-00` (hover: `background-tint-03`) | `border-02` (hover: `border-03`) |
| Checked / Indeterminate | `action-selection-05` (hover: `action-selection-04`) | —                                |
| Disabled unchecked      | `background-neutral-03`                              | `border-02`                      |
| Disabled checked        | `background-neutral-04`                              | —                                |

### CSS classes

| Class                    | Element           | Description                         |
| ------------------------ | ----------------- | ----------------------------------- |
| `.opal-checkbox`         | Root wrapper      | `inline-flex shrink-0`              |
| `.opal-checkbox-surface` | Visual surface    | 16x16, rounded, state-driven colors |
| `.opal-checkbox-input`   | Hidden `<input>`  | Screen-reader only                  |
| `.opal-checkbox-icon`    | Check / dash icon | 12x12, `stroke-text-light-05`       |

## Usage Examples

```tsx
import { InputCheckbox } from "@opal/components";

// Uncontrolled
<InputCheckbox onCheckedChange={(checked) => console.log(checked)} />

// Controlled
<InputCheckbox checked={isChecked} onCheckedChange={setIsChecked} />

// With label
<div className="flex items-center gap-2">
  <InputCheckbox id="terms" />
  <label htmlFor="terms">Accept terms</label>
</div>

// Indeterminate (e.g. "select all" with partial selection)
<InputCheckbox indeterminate />

// Disabled
<InputCheckbox disabled checked />
```

Formik: `InputCheckboxField` from `@opal/form`, bound to a `boolean` field.
