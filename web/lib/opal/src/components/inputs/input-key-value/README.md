# InputKeyValue and InputKeyValueList

**Import:** `import { InputKeyValue, InputKeyValueList, type KeyValue } from "@opal/components";`

## InputKeyValue

One key/value pair: two fields side by side, with no add or remove. Use it for a setting
that is exactly one pair, such as a link and its label.

With `keyTitle` or `valueTitle` set, a title row shows above the fields. With neither, there is
no title row: the row around the pair names it, and `aria-label` in `keyProps` and `valueProps`
names each field.

`item` holds the pair and `onChange` gets the next one. `keyError` and `valueError` show a red
message under their field. `keyProps` and `valueProps` take a `ref`, a `data-label` and an `aria-label` for
one field. `keyTitle`, `valueTitle`, the placeholders, `valueType`, `layout`, `disabled` and `tooltip`
work as in the list.

## InputKeyValueList

An editable list of key/value pairs: two columns, per-row remove, an add-line action, and
built-in validation (empty keys, duplicate keys) with plural summary messages. All labels come
from `OpalStrings` (`keyValue*`), overridable per instance via the title/label props.

`valueType` defaults to `"text"`. Set `valueType="password"` for secret values.
This uses `InputPasswordTypeIn`, with its mask, reveal toggle, and session replay exclusion.
Keys remain plain text. Reveal and hide do not change values or validation.
Adding or removing rows hides password values so reveal state cannot move to another credential.
Replacing or reordering credentials also hides them. Local typing preserves reveal state and focus.

`disabled` disables every field and the add and remove buttons. `tooltip` (`string | RichStr`) shows
on hover over the group, in any state. Inside `InputHorizontal` or `InputVertical`, the row's
`disabled` also disables it, and its `disabledTooltip` replaces `tooltip` while disabled. The reason
shows once, on the group, not on each field.
