# CharacterCount

**Import:** `import { CharacterCount, type CharacterCountProps } from "@opal/components";`

How many characters a field holds, out of its limit: `(12/500 characters)`.
Put it in the `rightChildren` of `InputVertical`, or beside the title of the
field.

## Props

| Prop         | Type                          | Default       | Description                                             |
| ------------ | ----------------------------- | ------------- | ------------------------------------------------------- |
| `value`      | `string \| null \| undefined` | —             | The text of the field. Its length is the count.         |
| `limit`      | `number`                      | —             | The most characters that the field takes.               |
| `sizePreset` | `"secondary" \| "main-ui"`    | `"secondary"` | Text size.                                              |

## States

| State     | When                  | Look           |
| --------- | --------------------- | -------------- |
| `default` | Under the limit       | Muted text     |
| `limit`   | Exactly at the limit  | Warning colour |
| `over`    | Over the limit        | Error colour   |

The root has `data-status` with the state. An input with `maxLength` stops at
the limit, so `over` shows only for a field that lets the user type more and
validates after.

The count is the length of the string, the unit that `maxLength` counts. The
count stays on one line.

## Accessibility

A screen reader does not read the count at each key. A polite live region
reads one message when the text reaches the limit, and one when it is over.

## Strings

The text comes from `OpalStrings`: `characterCount`,
`characterCountLimitReached` and `characterCountOver`.

## Usage

```tsx
<InputVertical
  title="Greeting"
  rightChildren={<CharacterCount value={greeting} limit={50} />}
  withLabel="greeting"
>
  <InputTypeIn value={greeting} maxLength={50} onChange={onChange} />
</InputVertical>
```
