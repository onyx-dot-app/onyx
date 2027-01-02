# Input Layouts

**Import:** `import { InputVertical, InputHorizontal, ... } from "@opal/layouts";`

Layout primitives for form fields. Arrange title, description, input controls, and Formik error
messages in vertical or horizontal orientations with optional `<label>` wrapping. Titles use
`font="main-ui-action"`; descriptions, sub-descriptions and error messages use `secondary-body`.

## Components

### Label

Low-level `<label>` wrapper with cursor styling. Most consumers should use `InputVertical` or
`InputHorizontal` with `withLabel` instead of using `Label` directly.

| Prop       | Type      | Default | Description                                           |
| ---------- | --------- | ------- | ----------------------------------------------------- |
| `label`    | `string`  | —       | Sets `htmlFor` to associate with a form element by id |
| `disabled` | `boolean` | `false` | Switches cursor to `not-allowed`                      |

### Vertical

Stacks title, description, input, error, and sub-description vertically.

| Prop              | Type                             | Default | Description                                                                                                          |
| ----------------- | -------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------------- |
| `withLabel`       | `boolean \| string`              | `false` | `false`: no label. `true`: implicit label (click-forwarding). `string`: label with `htmlFor` + Formik error display. |
| `disabled`        | `boolean`                        | `false` | Disables the input inside and dims the row's text. See [Disabled rows](#disabled-rows)                               |
| `disabledTooltip` | `string \| RichStr`              | —       | Why the row is disabled. Shown beside the input on row hover                                                         |
| `title`           | `string \| RichStr`              | —       | Section title                                                                                                        |
| `tag`             | `TagProps`                       | —       | Tag rendered beside the title                                                                                        |
| `description`     | `string \| RichStr`              | —       | Section description                                                                                                  |
| `subDescription`  | `string \| RichStr`              | —       | Text below the input                                                                                                 |
| `mutedTitle`      | `boolean`                        | `false` | A small muted title (`secondary-body`, `text-03`), as on a row that shows a saved value                             |
| `rightChildren`   | `string \| RichStr \| ReactNode` | —       | Right of the title row. Text or markdown renders as secondary text; any other node (e.g. a button) renders as given  |
| `suffix`          | `"optional" \| string`           | —       | Suffix after the title                                                                                               |
| `error`           | `string \| RichStr`              | —       | A red message under the input, for inputs outside Formik. Wins over `warning` and the Formik message.                |
| `warning`         | `string \| RichStr`              | —       | An amber message under the input, for inputs outside Formik. Replaces the Formik message.                            |

### Horizontal

Places title/description on the left, input control on the right.

| Prop              | Type                    | Default | Description                                                                                                                                                                                                                                                      |
| ----------------- | ----------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `withLabel`       | `boolean \| string`     | `false` | Same as Vertical                                                                                                                                                                                                                                                 |
| `disabled`        | `boolean`               | `false` | Same as Vertical                                                                                                                                                                                                                                                 |
| `disabledTooltip` | `string \| RichStr`     | —       | Same as Vertical                                                                                                                                                                                                                                                 |
| `center`          | `boolean`               | `false` | Vertically center the input with the label                                                                                                                                                                                                                       |
| `icon`            | `IconFunctionComponent` | —       | Optional icon rendered beside the title                                                                                                                                                                                                                          |
| `responsive`      | `boolean`               | `false` | Stack the control between title and description on narrow viewports (floats back to the right at `sm`). Best for text inputs; avoid for compact controls like toggles.                                                                                           |
| `fillInput`       | `boolean`               | `false` | Grow the control to fill the row (capped at the form input-column max, 240px) instead of hugging its content. Use for full-width inputs like selects/text fields; avoid for compact controls like toggles/switches. Forwarded to `ContentAction` as `fillRight`. |
| `title`           | `string \| RichStr`     | —       | Section title                                                                                                                                                                                                                                                    |
| `tag`             | `TagProps`              | —       | Tag rendered beside the title                                                                                                                                                                                                                                    |
| `description`     | `string \| RichStr`     | —       | Section description                                                                                                                                                                                                                                              |
| `suffix`          | `"optional" \| string`  | —       | Suffix after the title                                                                                                                                                                                                                                           |
| `error`           | `string \| RichStr`     | —       | A red message under the input, for inputs outside Formik. Wins over `warning` and the Formik message.                                                                                                                                                            |
| `warning`         | `string \| RichStr`     | —       | An amber message under the input, for inputs outside Formik. Replaces the Formik message.                                                                                                                                                                        |

With `withLabel`, hovering anywhere on the row also paints an `InputSwitch` child's hover state, since the whole row is the switch's hit area.

### Disabled rows

Disable a labeled input on its row, not on the input or with a `Disabled` wrapper:

```tsx
<InputHorizontal
  title="Search Mode"
  withLabel
  disabled={!enterpriseTier}
  disabledTooltip="Available on the Enterprise plan"
>
  <InputSwitch checked={enabled} onCheckedChange={save} />
</InputHorizontal>
```

- The row passes `disabled` and `disabledTooltip` to the Opal input inside it through context. The
  input is disabled if its own `disabled` or the row's is set, and draws its own disabled colours.
- While the row is disabled, hovering anywhere on it shows `disabledTooltip` beside the input, in
  place of the input's own `tooltip`. Leaving the row closes it.
- The row dims only its text (title, tag, description, sub-description), not the input.
- Keep a short disable (while a change saves) on the input itself, so the row does not dim.
- Use `Disabled` for regions that are not one input, such as a card of several rows.
- A disabled row inside a disabled region does not dim again. See `Disabled`'s "Stacked disabled
  states".

### InputErrorText

Renders an error or warning message with an icon.

| Prop       | Type                   | Default   | Description             |
| ---------- | ---------------------- | --------- | ----------------------- |
| `children` | `ReactNode`            | —         | Error/warning message   |
| `type`     | `"error" \| "warning"` | `"error"` | Controls icon and color |

### InputDivider

A horizontal rule with inline padding for separating field groups.

### InputPadder

Wraps children in standard `p-2 w-full` padding.

### InputColumns

Puts vertical inputs side by side. Each child is a column of equal width, 0.25rem from the next, and
the columns align at the top so the titles sit on one line. Use it for short related values, such
as a minimum and a maximum.

```tsx
<InputColumns>
  <InputVertical title="Minimum Length" withLabel>
    <InputNumber value={min} onChange={setMin} />
  </InputVertical>
  <InputVertical title="Maximum Length" withLabel>
    <InputNumber value={max} onChange={setMax} />
  </InputVertical>
</InputColumns>
```

## Usage

```tsx
import { InputVertical, InputHorizontal } from "@opal/layouts";
import { InputSwitch, InputSingleSelect } from "@opal/components";

// Vertical with Formik field binding
<InputVertical withLabel="email" title="Email" description="Your email address">
  <InputTypeInField name="email" />
</InputVertical>

// Horizontal with implicit label (click-forwarding)
<InputHorizontal withLabel title="Notifications" description="Enable notifications">
  <InputSwitch />
</InputHorizontal>

// No label (default) — for non-form children like buttons
<InputHorizontal title="Delete" description="Remove this item">
  <Button variant="danger">Delete</Button>
</InputHorizontal>

// Full-width input — the select grows to fill the row (capped at 240px)
<InputHorizontal
  withLabel="visibility"
  title="Query History Visibility"
  description="Control what is shown in query history"
  fillInput
>
  <InputSingleSelect ... />
</InputHorizontal>
```
