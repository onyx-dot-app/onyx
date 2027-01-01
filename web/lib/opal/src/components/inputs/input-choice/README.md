# InputChoice

**Import:** `import { InputChoice, type InputChoiceOption } from "@opal/components";`

Picks one of a few options that show side by side in a tinted strip. Use it for two to five
short options. `InputSingleSelect` holds a longer set.

The strip has the look of the `contained` list of `Tabs`: a tinted bar, and one surface that slides
from the selected option to the next. The strip is 36px tall (`size="md"`) or 28px (`size="sm"`), with 12px corners, and an option sits 2px inside it;
and a click anywhere in an option selects it. Reduced motion turns the slide off.

## Props

| Prop            | Type                     | Default | Description                                                                                            |
| --------------- | ------------------------ | ------- | ------------------------------------------------------------------------------------------------------ |
| `options`       | `InputChoiceOption<T>[]` | —       | `value`, `label`, and optional `icon`, `rightIcon`, `description` (tooltip), `ariaLabel` and `disabled` |
| `value`         | `T \| null`              | —       | The selected value. `null` selects no option                                                           |
| `onValueChange` | `(value: T) => void`     | —       | Fires on each click, also on the selected option                                                       |
| `label`         | `string`                 | —       | The accessible name of the group                                                                       |
| `size`          | `"md" \| "sm"`           | `"md"`  | 36px or 28px                                                                                           |
| `disabled`      | `boolean`                | `false` | Disables every option                                                                                  |
| `iconOnly`      | `boolean`                | `false` | An option with an icon shows the icon alone; its label becomes the accessible name and default tooltip |
| `readOnly`      | `boolean`                | `false` | Shows only the selected icon and label. Omit `onValueChange`.                                          |
| `readingAid`    | `boolean`                | `false` | Keeps a view control usable inside a read-only region.                                                 |
| `loading`       | `boolean`                | `false` | Work behind the choice is running: a spinner shows at the end of the strip, and the options stay usable |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables the choice.

The keys are those of `Tabs`. The strip is one tab stop: Tab reaches the selected option, or the
first one when none is selected. The arrow keys, Home and End move to an option and select it, and
the arrow keys go round from the last option to the first.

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
