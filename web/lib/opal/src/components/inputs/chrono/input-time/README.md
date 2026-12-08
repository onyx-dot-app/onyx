# InputTime

**Import:** `import { InputTime, type TimeValue } from "@opal/components";`

Segmented 24-hour time field on the shared `.opal-input` chrome, the Figma `Input/Time`. Mono `HH:MM:SS` segments accept typed input (auto-advance, backspace to the previous segment, Left/Right arrows across segment edges, commit on blur or Enter once the segments form a valid time), and invalid drafts revert to the committed value. No picker surface, the field is the whole interaction.

```tsx
<InputTime value={time} onChange={setTime} clearable />
```

## Props

| Prop          | Type                                | Default | Description                                                                                                                                                                                               |
| ------------- | ----------------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `value`       | `TimeValue \| null`                 | —       | Selected time, 24-hour (required, controlled)                                                                                                                                                             |
| `onChange`    | `(time: TimeValue \| null) => void` | —       | Fires on commit, `null` when cleared                                                                                                                                                                      |
| `error`       | `boolean`                           | `false` | Error chrome on the field                                                                                                                                                                                 |
| `disabled`    | `boolean`                           | `false` | Disabled chrome, segments inert, clear action hidden                                                                                                                                                      |
| `tooltip`     | `string \| RichStr`                 | —       | Shown on hover, in any state                                                                                                                                                                              |
| `loading`     | `boolean`                           | `false` | Work behind the field is running, such as saving its value: a spinner shows at the field's end, before its own controls, and the field stays usable. Use it, not `disabled`, for a field's own short save |
| `clearable`   | `boolean`                           | `false` | Shows a clear action while a value is set and the field is enabled                                                                                                                                        |
| `showSeconds` | `boolean`                           | `true`  | Shows the seconds segment. Hidden seconds commit as zero.                                                                                                                                                 |
| `id`          | `string`                            | —       | Applied to the hours segment for `<label htmlFor>`; the label then names it in place of "Hours"                                                                                                           |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables
the field, and its `disabledTooltip` replaces `tooltip` while disabled.

`TimeValue` is `{ hours: number; minutes: number; seconds: number }`, always 24-hour. The segment chrome is shared with `InputDatePicker` (`.opal-input-segment` in `inputs/shared.css`).
