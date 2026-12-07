# InputMultiSelect

**Import:** `import { InputMultiSelect, type InputMultiSelectProps } from "@opal/components";`

Several picks from a set, with nothing to type. The chosen options are `Tag`
chips that make up the whole field on the `.opal-input` chrome; a focusable
combobox element takes the keyboard, a click toggles the list open and closed
(focus alone does not open it), and the list always shows the full set. The
type-in sibling is [InputMultiComboBox](../input-multi-combo-box/README.md).

A chosen option becomes a tag whose `id` is the option's `value` (via
`onSelectOption`); choosing it again, in the list or on the chip, removes it
through `onRemoveTag`. A chip shows its option's `icon`, when it has one. A
tag outside the set flags the chrome's error variant. Backspace or ArrowLeft
on the focused field arms the last chip; ArrowLeft and ArrowRight walk the
chips and ArrowRight off the last returns to the field; Backspace on an armed
chip removes it and arms the one before, so repeated presses clear chips one
by one. Chips are not Tab stops, so Tab leaves the field. `search` and
foldable dividers work as on [InputSingleSelect](../input-single-select/README.md#search).

```tsx
<InputMultiSelect
  tags={tags}
  options={groupOptions}
  onSelectOption={(option) =>
    setTags((prev) => [...prev, { id: option.value, label: option.title }])
  }
  onRemoveTag={(id) => setTags((prev) => prev.filter((t) => t.id !== id))}
  placeholder={t("groups.placeholder")}
/>
```

## Props

Every [InputTypeInTag](../../texts/input-type-in-tag/README.md) chrome prop (`tags`, `onRemoveTag`, `variant`, `disabled`, `icon`, `onClear`, `minRows`, `maxRows`), plus:

| Prop                | Type                             | Default        | Description                                                                                                                                                                                               |
| ------------------- | -------------------------------- | -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `options`           | `SelectOptions`                  | **(required)** | Loose options and dividers, in order                                                                                                                                                                      |
| `onSelectOption`    | `(option: SelectOption) => void` | **(required)** | Called when an option is chosen                                                                                                                                                                           |
| `placeholder`       | `string`                         | **(required)** | Names the combobox element and shows while there are no chips                                                                                                                                             |
| `search`            | `boolean`                        | `false`        | A search field at the top of the list filters the rows; see [InputSingleSelect](../input-single-select/README.md#search)                                                                                  |
| `dropdownMaxHeight` | `string`                         | `"15rem"`      | Max height of the dropdown in CSS units                                                                                                                                                                   |
| `showTags`          | `boolean`                        | `true`         | `false` keeps the chosen options out of the field: they show only as selected rows in the list, for a caller that lists them elsewhere                                                                    |
| `tooltip`           | `string \| RichStr`              | —              | Shown on hover, in any state                                                                                                                                                                              |
| `loading`           | `boolean`                        | `false`        | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables
the field, and its `disabledTooltip` replaces `tooltip` while disabled.

Formik: `InputMultiSelectField` from `@opal/form`, whose value is `string[]` of option values.
