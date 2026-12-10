# InputChoice

**Import:** `import { InputChoice, type InputChoiceOption } from "@opal/components";`

Picks one of a few options that show side by side in a bordered strip. Use it for two to five
short options. `InputSingleSelect` holds a longer set. Built on `SelectButton`.

## Props

| Prop            | Type                           | Default | Description                                             |
| --------------- | ------------------------------ | ------- | ------------------------------------------------------- |
| `options`       | `InputChoiceOption<T>[]`       | —       | `value`, `label`, and optional `icon` and `disabled`    |
| `value`         | `T \| null`                    | —       | The selected value. `null` selects no option            |
| `onValueChange` | `(value: T) => void`           | —       | Fires on each click, also on the selected option        |
| `label`         | `string`                       | —       | The accessible name of the group                        |
| `size`          | `"md" \| "sm"`                 | `"md"`  | Button size                                             |
| `disabled`      | `boolean`                      | `false` | Disables every option                                   |
| `iconOnly`      | `boolean`                      | `false` | An option with an icon shows the icon alone; its label becomes the tooltip and accessible name |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables the choice.

`InputChoiceStrip` is the strip alone, for a control that puts its own buttons in it, such as
`InputDateRangePicker`. It is not in the package barrel.

## Usage

```tsx
<InputChoice
  label="Density"
  value={density}
  onValueChange={setDensity}
  options={[
    { value: "compact", label: "Compact" },
    { value: "normal", label: "Normal" },
    { value: "wide", label: "Wide" },
  ]}
/>
```
