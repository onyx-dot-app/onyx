# InputDateRangePicker

**Import:** `import { InputDateRangePicker, rangeForInclusiveDays, type DateRange } from "@opal/components";`

A preset-strip date-range control: 1D / 7D / 1M / 3M buttons plus a "Custom" trigger that opens
the Opal `Calendar` in a popover for an arbitrary range. The active custom range renders as its
formatted span (e.g. "Mar 3 – Apr 1"). The presets and calendar trigger share the strip and buttons from `InputChoice`.

## Props

| Prop            | Type                         | Default | Description                                                                                       |
| --------------- | ---------------------------- | ------- | ------------------------------------------------------------------------------------------------- |
| `value`         | `DateRange`                  | —       | Controlled range (or unset)                                                                       |
| `onValueChange` | `(value: DateRange) => void` | —       | Fires on preset pick or custom-range commit                                                       |
| `size`          | `"md" \| "sm"`               | `"md"`  | Button size                                                                                       |
| `disabled`      | `boolean`                    | `false` | Disables every preset and the custom trigger                                                      |
| `tooltip`       | `string \| RichStr`          | —       | Shown on hover, in any state                                                                      |
| `loading`       | `boolean`                    | `false` | Work behind the field is running: a spinner shows at the group's end, and the presets stay usable |
| `allTime`       | `boolean`                    | `false` | Adds an "All Time" choice at the end. It sets `value` to `undefined`, which shows it as selected  |

Inside `InputHorizontal` or `InputVertical`, the row's `disabled` also disables
the picker, and its `disabledTooltip` replaces `tooltip` while disabled.

All labels — preset names, the group and custom-range aria labels — come from `OpalStrings`
(`dateRange*` keys), bridged from the `opal.dateRange` catalog namespace.
