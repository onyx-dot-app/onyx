"use client";

import "@opal/components/inputs/input-image/styles.css";
import { lazy, Suspense, useState } from "react";
import { SvgEdit, SvgImage, SvgPlus, SvgTrash } from "@opal/icons";
import { AvatarButton } from "@opal/components/buttons/avatar-button/components";
import { Dropdown } from "@opal/components/dropdown/components";
import type { DropdownMenuItem } from "@opal/components/dropdown/types";
import { toast } from "@opal/layouts/toast/store";
import { useOpalStrings } from "@opal/strings";
import { useImageDropzone } from "@opal/hooks/useImageDropzone";
import type { RichStr } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

// The crop dialog brings the cropper library, so it loads on first use.
const InputImageCropModal = lazy(
  () => import("@opal/components/inputs/input-image/crop-modal")
);

const ACCEPTED_TYPES = {
  "image/png": [".png"],
  "image/jpeg": [".jpg", ".jpeg"],
  "image/webp": [".webp"],
};
/** The largest file that the crop dialog opens. */
const MAX_FILE_BYTES = 10 * 1024 * 1024;

export interface InputImageProps {
  /** The current image. Without one, the control shows `placeholder`. */
  src?: string | null;
  /** Diameter in pixels. @default 120 */
  size?: number;
  /**
   * Shown at `size` while there is no image, e.g. an avatar with initials.
   * Default: a dashed circle with a plus.
   */
  placeholder?: React.ReactNode;
  /**
   * The button's accessible name. Default: "Edit image" with an image and
   * "Upload image" without.
   */
  "aria-label"?: string;
  disabled?: boolean;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /**
   * Receives the cropped image: a square PNG. The control shows busy until a
   * returned promise settles.
   */
  onChange: (image: File) => void | Promise<void>;
  /**
   * Adds Remove to the menu. The control shows busy until a returned promise
   * settles.
   */
  onRemove?: () => void | Promise<void>;
}

/**
 * A round image that the user sets, such as a profile photo or a logo. It
 * owns the whole flow: the pencil on hover, the menu (edit, replace, remove),
 * the file picker, a drop of a file, and the crop dialog.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
export default function InputImage({
  src,
  size = 120,
  placeholder,
  "aria-label": ariaLabel,
  disabled: disabledProp,
  tooltip,
  onChange,
  onRemove,
}: InputImageProps) {
  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const [menuOpen, setMenuOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toCrop, setToCrop] = useState<File | null>(null);
  const blocked = disabled || busy;

  async function whileBusy(work: () => void | Promise<void>) {
    setBusy(true);
    try {
      await work();
    } finally {
      setBusy(false);
    }
  }

  const { isDragActive, getRootProps, getInputProps, openFilePicker } =
    useImageDropzone({
      accept: ACCEPTED_TYPES,
      disabled: blocked,
      onImageAccepted: (file) => {
        if (file.size > MAX_FILE_BYTES) {
          toast.error(strings.imageTooLarge);
          return;
        }
        setToCrop(file);
      },
      onImageRejected: () => toast.error(strings.imageInvalidType),
    });

  // The crop dialog works on a file, so an edit loads the current image.
  async function editCurrent() {
    if (!src) return;
    setBusy(true);
    try {
      const response = await fetch(src);
      if (!response.ok) throw new Error(`Image request: ${response.status}`);
      const image = await response.blob();
      setToCrop(new File([image], "image", { type: image.type }));
    } catch (error) {
      console.error(error);
      toast.error(strings.imageLoadFailed);
    } finally {
      setBusy(false);
    }
  }

  const items: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "edit",
      icon: SvgEdit,
      title: strings.imageEdit,
      onSelect: () => void editCurrent(),
    },
    {
      kind: "action",
      id: "replace",
      icon: SvgImage,
      title: strings.imageReplace,
      onSelect: openFilePicker,
    },
  ];
  if (onRemove) {
    items.push({
      kind: "action",
      id: "remove",
      icon: SvgTrash,
      danger: true,
      title: strings.imageRemove,
      onSelect: () => void whileBusy(onRemove),
    });
  }

  return (
    <>
      {toCrop && (
        <Suspense fallback={null}>
          <InputImageCropModal
            file={toCrop}
            onCancel={() => setToCrop(null)}
            onSave={(image) => {
              setToCrop(null);
              void whileBusy(() => onChange(image));
            }}
          />
        </Suspense>
      )}
      <InputTooltip tooltip={tooltip}>
        <div
          {...getRootProps()}
          className="opal-input-image"
          data-drag-active={isDragActive || undefined}
        >
          <input {...getInputProps()} />
          <Dropdown
            open={menuOpen}
            onOpenChange={setMenuOpen}
            disabled={!src || blocked}
            width={40}
            align="end"
          >
            <Dropdown.Trigger asChild>
              <AvatarButton
                size={size}
                busy={blocked}
                {...(src
                  ? { "aria-label": ariaLabel ?? strings.imageEdit }
                  : {
                      // No image: the button opens the file picker, not a menu.
                      "aria-label": ariaLabel ?? strings.imageUpload,
                      "aria-haspopup": undefined,
                      "aria-expanded": undefined,
                      "aria-controls": undefined,
                      onClick: () => {
                        if (!blocked) openFilePicker();
                      },
                    })}
              >
                {src ? (
                  <img src={src} alt="" className="opal-input-image-image" />
                ) : (
                  (placeholder ?? (
                    <span className="opal-input-image-empty">
                      <SvgPlus />
                    </span>
                  ))
                )}
              </AvatarButton>
            </Dropdown.Trigger>
            <Dropdown.Data label={strings.imageOptions} items={items} />
          </Dropdown>
        </div>
      </InputTooltip>
    </>
  );
}
