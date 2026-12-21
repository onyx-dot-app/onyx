# InputImage

**Import:** `import { InputImage, type InputImageProps } from "@opal/components";`

A round image that the user sets, such as a profile photo or a workspace logo.
It is the only image picker of the app, and it owns the whole flow. The caller
gives the current image and saves the result.

- **The button:** a secondary `md` Opal `Button` in the middle of the image.
  It does not scale with the image, but it always fits inside it: on an
  image of 96px or more it says "Edit" (`md`); below that it shows the pencil
  only (`sm` from 56px, `xs` below 56px). It shows on hover, on keyboard
  focus, while its menu, the file picker or the crop dialog is open, and always
  on a touch screen. While one of those three is open, it holds its hover look.
- **The blur:** while the button shows on hover, on focus or with one of those
  three open, the image behind it is blurred inside its circle.
- **The whole image is clickable:** a click anywhere on the circle does what
  the button does, and the menu opens from the button. The button has its
  hover look only while the pointer is on the button itself.
- **An image that does not load** shows the placeholder. The menu stays, so
  the user can replace or remove it. A new `src` tries again.
- **No image:** the button opens the file picker. The default placeholder is
  a dashed circle with a `text-02` plus; the plus gives its place to the
  button on hover and focus.
- **With an image:** the button opens a menu: Edit image, Replace image, and
  Remove image (with `onRemove`).
- **Edit image** opens the crop dialog on the current image.
- **Replace image**, or a file dropped on the control, opens the crop dialog on
  the new file. PNG, JPEG and WebP files of 10 MB or less are accepted.
- **The crop dialog** moves and zooms the image in a round frame. Save gives
  `onChange` a square PNG of 512px.

Its labels come from `OpalStrings` (`image*`). It shows a toast for a file of
the wrong type or size and for an image that does not load. The caller shows
its own error when the save fails.

## Props

| Prop          | Type                                     | Default           | Description                                                                                     |
| ------------- | ---------------------------------------- | ----------------- | ----------------------------------------------------------------------------------------------- |
| `src`         | `string \| null`                         | —                 | The current image. Without one, the control shows `placeholder`                                 |
| `size`        | `number`                                 | `120`             | Diameter in pixels                                                                              |
| `placeholder` | `ReactNode`                              | A dashed plus     | Shown at `size` while there is no image, e.g. an avatar with initials                           |
| `aria-label`  | `string`                                 | Edit/Upload image | The button's accessible name                                                                    |
| `disabled`    | `boolean`                                | `false`           | Blocks the control. A disabled row (`InputHorizontal`/`InputVertical`) sets it too              |
| `tooltip`     | `string \| RichStr`                      | —                 | Shown on hover, in any state. A disabled row's `disabledTooltip` replaces it                    |
| `onChange`    | `(image: File) => void \| Promise<void>` | —                 | Receives the cropped PNG. The control shows busy until a returned promise settles               |
| `onRemove`    | `() => void \| Promise<void>`            | —                 | Adds Remove image to the menu. The control shows busy until a returned promise settles          |

## Usage

```tsx
<InputImage
  src={photoUrl}
  size={40}
  placeholder={<UserAvatar name={name} size={40} />}
  onChange={async (image) => {
    await upload(image);
  }}
  onRemove={removePhoto}
/>
```
