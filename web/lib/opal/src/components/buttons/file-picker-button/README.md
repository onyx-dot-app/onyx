# FilePickerButton

**Import:** `import { FilePickerButton, type FilePickerButtonProps } from "@opal/components";`

A `Button` that opens the file picker and takes files and folders dropped on it. It renders the hidden
file input itself, so callers need no raw `<input>`. A dropped folder's files keep their folder path in
`path`. For a field that holds files, with drop and paste, use `InputSingleUpload` or
`InputMultiUpload` instead.

It is a `Button` on `useFilePicker` from `@opal/hooks`. For another control, such as a menu item or a
whole page that takes drops, call the hook:

```tsx
const picker = useFilePicker({
  onFiles: upload,
  inputLabel: "Upload files",
  accept: { "text/csv": [".csv"] }, // optional; a refused file goes to onRejected
  onRejected: (rejections) => toast.error(rejections[0]?.errors[0]?.message ?? ""),
  trackPageDrag: true, // drag is "page" while files are over the window
});

<div {...picker.getRootProps()}>
  {picker.fileInput}
  {picker.drag !== null && <DropOverlay over={picker.drag === "over"} />}
</div>;
// elsewhere: onSelect={picker.openFilePicker}
```

`useFilePicker` options: `onFiles`, `inputLabel`, `disabled`, `multiple` (default `true`), `accept`
(MIME types mapped to extensions), `onRejected`, `allOrNothing` (a drop with a refused file takes
none), `paste` (default `true`) and `trackPageDrag` (default `false`). It returns `getRootProps`,
`rootRef`, `getInputProps`, `fileInput`, `openFilePicker` and `drag` (`"over"`, `"page"` or `null`).

## Props

Takes every `Button` prop except `onClick`, `href` and `type`, plus:

| Prop         | Type                      | Default | Description                                                  |
| ------------ | ------------------------- | ------- | ------------------------------------------------------------ |
| `inputLabel` | `string`                  | —       | Accessible name of the file input; tests select it by this   |
| `multiple`   | `boolean`                 | `true`  | Whether several files can be picked                          |
| `onFiles`    | `(files: File[]) => void` | —       | Receives the picked or dropped files                         |

## Usage

```tsx
<FilePickerButton
  icon={SvgPlus}
  prominence="tertiary"
  inputLabel="Add skill files"
  onFiles={(files) => void add(files)}
>
  Add File
</FilePickerButton>
```
