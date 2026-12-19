"use client";

import { type ReactElement } from "react";
import type { DropzoneOptions, FileRejection } from "react-dropzone";
import useFilePicker from "@opal/hooks/useFilePicker";

const ACCEPTED_IMAGE_TYPES = {
  "image/png": [".png"],
  "image/jpeg": [".jpeg", ".jpg"],
};

export interface UseImageDropzoneOptions {
  /** Callback when a valid image file is dropped/selected */
  onImageAccepted: (file: File) => void;
  /** Callback when file is rejected (wrong type, too many files, etc.) */
  onImageRejected?: (rejections: FileRejection[]) => void;
  /** Whether dropzone is disabled */
  disabled?: boolean;
  /** Custom accepted file types - defaults to png, jpeg, jpg */
  accept?: DropzoneOptions["accept"];
}

export interface UseImageDropzoneReturn {
  /** Whether user is actively dragging files over the drop zone */
  isDragActive: boolean;
  /** Props to spread onto the drop zone container element */
  getRootProps: ReturnType<typeof useFilePicker>["getRootProps"];
  /** Props to spread onto a hidden input element */
  getInputProps: ReturnType<typeof useFilePicker>["getInputProps"];
  /** The hidden file input, for callers that render no raw `<input>` */
  fileInput: ReactElement;
  /** The file picker of the operating system is open. */
  isFileDialogActive: boolean;
  /** Programmatically open the file picker (for click-to-edit) */
  openFilePicker: () => void;
}

/** A single-image `useFilePicker`. */
export function useImageDropzone({
  onImageAccepted,
  onImageRejected,
  disabled = false,
  accept = ACCEPTED_IMAGE_TYPES,
}: UseImageDropzoneOptions): UseImageDropzoneReturn {
  const {
    drag,
    getRootProps,
    getInputProps,
    fileInput,
    openFilePicker,
    isFileDialogActive,
  } = useFilePicker({
    onFiles: (files) => {
      const file = files[0];
      if (file) onImageAccepted(file);
    },
    onRejected: onImageRejected,
    accept,
    multiple: false,
    allOrNothing: true,
    disabled,
  });

  return {
    isDragActive: drag === "over",
    isFileDialogActive,
    getRootProps,
    getInputProps,
    fileInput,
    openFilePicker,
  };
}
