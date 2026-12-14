"use client";

import { createElement, type ReactElement } from "react";
import { useDropzone } from "react-dropzone";

export interface UseFileDropzoneOptions {
  /** Receives the picked or dropped files, of any type. */
  onFiles: (files: File[]) => void;
  /** No picking or dropping. */
  disabled?: boolean;
}

export interface UseFileDropzoneReturn {
  /** Files are dragged over the drop zone. */
  isDragActive: boolean;
  /** Props to spread onto the drop zone element. */
  rootProps: ReturnType<ReturnType<typeof useDropzone>["getRootProps"]>;
  /** The hidden file input, for callers that render no raw `<input>`. */
  fileInput: ReactElement;
  /** Opens the file picker. */
  openFilePicker: () => void;
}

/** A drop zone and file picker that take several files of any type. A
 * click on the zone does not open the picker; call `openFilePicker`. */
export function useFileDropzone({
  onFiles,
  disabled = false,
}: UseFileDropzoneOptions): UseFileDropzoneReturn {
  // The zone wraps other controls, so it stays enabled: a disabled zone
  // marks everything in it aria-disabled. A disabled zone drops nothing.
  const { getRootProps, getInputProps, open, isDragActive } = useDropzone({
    onDrop: (files) => {
      if (!disabled && files.length > 0) onFiles(files);
    },
    multiple: true,
    noClick: true,
    noKeyboard: true,
  });
  return {
    isDragActive: isDragActive && !disabled,
    rootProps: getRootProps(),
    fileInput: createElement("input", getInputProps()),
    openFilePicker: open,
  };
}
