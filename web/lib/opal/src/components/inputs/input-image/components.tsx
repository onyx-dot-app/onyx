"use client";

import "@opal/components/inputs/input-image/styles.css";
import { lazy, Suspense, useRef, useState } from "react";
import { SvgEdit, SvgImage, SvgPlus, SvgTrash } from "@opal/icons";
import { Button } from "@opal/components/buttons/button/components";
import { Dropdown } from "@opal/components/dropdown/components";
import type { DropdownMenuItem } from "@opal/components/dropdown/types";
import { toast } from "@opal/layouts/toast/store";
import { useOpalStrings } from "@opal/strings";
import { useImageDropzone } from "@opal/hooks/useImageDropzone";
import type { RichStr, SizeVariants } from "@opal/types";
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
/** The smallest image whose button says "Edit". Below it, the pencil only. */
const LABELLED_BUTTON_MIN_PX = 96;
/** The smallest image whose pencil-only button is `sm`. Below it, `xs`. */
const SMALL_BUTTON_MIN_PX = 56;

function buttonSizeFor(
  imagePx: number
): Extract<SizeVariants, "md" | "sm" | "xs"> {
  if (imagePx >= LABELLED_BUTTON_MIN_PX) return "md";
  if (imagePx >= SMALL_BUTTON_MIN_PX) return "sm";
  return "xs";
}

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
 * owns the whole flow: the edit button on hover, the menu (edit, replace, remove),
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
  // The menu was open when a press on the image began. The press closes it
  // (an outside press), so its click must not open it again.
  const closedByPressRef = useRef(false);
  const [busy, setBusy] = useState(false);
  const [toCrop, setToCrop] = useState<File | null>(null);
  const blocked = disabled || busy;
  // An image that does not load shows the placeholder. A new `src` tries
  // again. The menu stays, so the user can replace or remove it.
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const shownSrc = src && src !== failedSrc ? src : null;
  // The button fits inside the image: "Edit" on a large image, the pencil
  // alone on a small one.
  const buttonSize = buttonSizeFor(size);
  const label =
    size >= LABELLED_BUTTON_MIN_PX ? strings.imageEditButton : undefined;

  async function whileBusy(work: () => void | Promise<void>) {
    setBusy(true);
    try {
      await work();
    } finally {
      setBusy(false);
    }
  }

  const {
    isDragActive,
    isFileDialogActive,
    getRootProps,
    getInputProps,
    openFilePicker,
  } = useImageDropzone({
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

  // The user is in the menu, the file picker or the crop dialog. The
  // pointer is then off the image: the button stays, with its hover look.
  const engaged = menuOpen || isFileDialogActive || toCrop !== null;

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
          style={{ width: `${size / 16}rem`, height: `${size / 16}rem` }}
          data-drag-active={isDragActive || undefined}
          data-busy={blocked || undefined}
          data-open={engaged || undefined}
        >
          <input {...getInputProps()} />
          <div className="opal-input-image-frame">
            {shownSrc ? (
              <img
                src={shownSrc}
                alt=""
                className="opal-input-image-image"
                onError={() => setFailedSrc(shownSrc)}
              />
            ) : (
              (placeholder ?? (
                <span className="opal-input-image-empty">
                  <SvgPlus />
                </span>
              ))
            )}
          </div>
          {/* The rest of the image does what the button does. It is not a
              second control: the button is the one for the keyboard and
              for screen readers. */}
          <div
            className="opal-input-image-hit"
            role="presentation"
            onPointerDownCapture={() => {
              closedByPressRef.current = menuOpen;
            }}
            onClick={() => {
              const closedByPress = closedByPressRef.current;
              closedByPressRef.current = false;
              if (blocked || closedByPress) return;
              if (src) setMenuOpen(true);
              else openFilePicker();
            }}
          />
          <div className="opal-input-image-action">
            {/* One button in every state, so it keeps focus while its
                image changes. A save does not disable it, for the same
                reason: it ignores clicks meanwhile. */}
            <Dropdown
              open={menuOpen}
              onOpenChange={setMenuOpen}
              disabled={!src || blocked}
              width={40}
              align="start"
            >
              <Dropdown.Trigger asChild>
                <Button
                  icon={SvgEdit}
                  prominence="secondary"
                  size={buttonSize}
                  // Not the outline of an open secondary trigger.
                  interaction={engaged ? "hover" : undefined}
                  disabled={disabled}
                  aria-busy={busy || undefined}
                  {...(src
                    ? { "aria-label": ariaLabel ?? strings.imageEdit }
                    : {
                        // No image: the button opens the file picker, not
                        // a menu.
                        "aria-label": ariaLabel ?? strings.imageUpload,
                        "aria-haspopup": undefined,
                        "aria-expanded": undefined,
                        "aria-controls": undefined,
                        onClick: () => {
                          if (!blocked) openFilePicker();
                        },
                      })}
                >
                  {label}
                </Button>
              </Dropdown.Trigger>
              <Dropdown.Data label={strings.imageOptions} items={items} />
            </Dropdown>
          </div>
        </div>
      </InputTooltip>
    </>
  );
}
