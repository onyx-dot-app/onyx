# Opal Components

High-level UI components built on the [`@opal/core`](../core/) primitives. Every component in this directory delegates state styling (hover, active, disabled) to `Interactive.Stateless` or `Interactive.Stateful` via CSS data-attributes and the `--interactive-foreground` / `--interactive-foreground-icon` custom properties — no duplicated Tailwind class maps.

## Package export

Components are exposed via:

```ts
import { Button, SelectButton, Badge } from "@opal/components";
```

The barrel file at `index.ts` re-exports each component and its prop types. Each component imports its own `styles.css` internally.

## Components

| Component                                                         | Description                                                               | Docs                                                          |
| ----------------------------------------------------------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------- |
| [Button](./buttons/button/)                                       | Label and/or icon-only stateless button                                   | [README](./buttons/button/README.md)                          |
| [AttachmentItemButton](./buttons/attachment-item-button/)         | File-like resource row: icon/image tile, content, center and action slots | [README](./buttons/attachment-item-button/README.md)          |
| [SelectButton](./buttons/select-button/)                          | Stateful button: toggles, dropdown triggers (chevron) and filters         | [README](./buttons/select-button/README.md)                   |
| [RowAction](./buttons/row-action/)                                | A row's value or action: button, dropdown trigger, link or static         | [README](./buttons/row-action/README.md)                      |
| [Badge](./badge/)                                                 | Small colored label for status/category metadata                          | [README](./badge/README.md)                                   |
| [BadgeButton](./badge-button/)                                    | A clickable Badge: a button or a filter toggle                            | [README](./badge-button/README.md)                            |
| [Tag](./tag/)                                                     | Gray removable or clickable pill (tag fields, tag lists)                  | [README](./tag/README.md)                                     |
| [Keycap](./keycap/)                                               | A keyboard key in a box, and `KeyHints`: a row of shortcut hints          | [README](./keycap/README.md)                                  |
| [CharacterCount](./character-count/)                              | A field's character count out of its limit, with limit and error states   | [README](./character-count/README.md)                         |
| [ReadOnlyRegion](./read-only-region/)                             | A region the user can see but not use: dimmed, no pointer, focus or keys  | [README](./read-only-region/README.md)                        |
| [FileTree](./file-tree/)                                          | Files grouped by folder in a keyboard tree, folders opening and closing   | [README](./file-tree/README.md)                               |
| [InputDateRangePicker](./inputs/chrono/input-date-range-picker/)  | Preset date-range strip with a custom-range calendar popover              | [README](./inputs/chrono/input-date-range-picker/README.md)   |
| [InputChoice](./inputs/input-choice/)                             | Pick one of a few options shown side by side in a strip                   | [README](./inputs/input-choice/README.md)                     |
| [InputSingleUpload](./inputs/uploads/input-single-upload/)        | Upload control in the input chrome: pick, drop or paste                   | [README](./inputs/uploads/input-single-upload/README.md)      |
| [InputMultiUpload](./inputs/uploads/input-multi-upload/)          | Upload control for many files, shown as removable tags                    | [README](./inputs/uploads/input-multi-upload/README.md)       |
| [InputAvatar](./inputs/input-avatar/)                             | Avatar frame with primary input chrome                                    | [README](./inputs/input-avatar/README.md)                     |
| [InputImage](./inputs/input-image/)                               | Round image picker: menu, file drop and crop dialog                       | [README](./inputs/input-image/README.md)                      |
| [InputColor](./inputs/input-color/) | Hex color field with a swatch that opens a picker |
| [InputKeyValue](./inputs/input-key-value/)                        | One key/value pair: two titled fields                                     |
| [InputKeyValueList](./inputs/input-key-value/)                    | Key/value pair list editor with validation                                |
| [InputSingleSelect](./inputs/dropdowns/input-single-select/)      | Pick one from a set; nothing to type, like a native select                | [README](./inputs/dropdowns/input-single-select/README.md)    |
| [InputSingleComboBox](./inputs/dropdowns/input-single-combo-box/) | Pick one from a set by typing to filter, with closed/open set modes       | [README](./inputs/dropdowns/input-single-combo-box/README.md) |
| [InputMultiSelect](./inputs/dropdowns/input-multi-select/)        | Pick several from a set as chips; nothing to type                         | [README](./inputs/dropdowns/input-multi-select/README.md)     |
| [InputMultiComboBox](./inputs/dropdowns/input-multi-combo-box/)   | Pick several from a set as chips beside a filtering text input            | [README](./inputs/dropdowns/input-multi-combo-box/README.md)  |
| [InputTypeInTag](./inputs/texts/input-type-in-tag/)               | Tags-in-input free tagging (Figma Input/Tags)                             | [README](./inputs/texts/input-type-in-tag/README.md)          |
| [InputCheckbox](./inputs/booleans/input-checkbox/)                | Checkbox with checked/indeterminate states                                | [README](./inputs/booleans/input-checkbox/README.md)          |
| [InputSwitch](./inputs/booleans/input-switch/)                    | On/off toggle switch                                                      | [README](./inputs/booleans/input-switch/README.md)            |
| [InputNumber](./inputs/numbers/input-number/)                     | Number field with steppers and reset                                      | [README](./inputs/numbers/input-number/README.md)             |
| [InputCurrency](./inputs/numbers/input-currency/)                 | Segmented currency amount field (whole . fraction)                        | [README](./inputs/numbers/input-currency/README.md)           |
| [InputSlider](./inputs/numbers/input-slider/)                     | Slider for one number in a range                                          | [README](./inputs/numbers/input-slider/README.md)             |
| [InputList](./inputs/input-list/)                                 | Type-and-Enter list builder with removable chips below                    | [README](./inputs/input-list/README.md)                       |

## Adding new components

1. Create a directory under `components/` in kebab-case (e.g. `components/inputs/text-input/`)
2. Add a `styles.css` for layout-only CSS (colors come from Interactive primitives)
3. Add a `components.tsx` with the component and its exported props type
4. Import `styles.css` at the top of your `components.tsx`
5. Add a `README.md` inside the component directory with architecture, props, and usage examples
6. In `components/index.ts`, re-export the component:
   ```ts
   export {
     TextInput,
     type TextInputProps,
   } from "@opal/components/inputs/text-input/components";
   ```
