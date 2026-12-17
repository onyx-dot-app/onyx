# PillSelector

Use `PillSelector` from `@opal/components` to choose one value in a compact group.

Pass an accessible group name with `aria-label`, an array of `options`, the current
`value`, and an `onChange` handler. A `null` value leaves all buttons unpressed.
Each option has a unique string `value`, an `icon`, and a `label`. The tooltip
shows the option's `description` if supplied, or its label.

- Set `showLabels` to show each label beside its icon.
- Set `disabled` on the group or on individual options to prevent changes.
- Set `readOnly` and omit `onChange` to show only the selected icon and label.
