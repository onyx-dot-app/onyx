"use client";

import {
  createElement,
  type ReactElement,
  type RefObject,
  useEffect,
  useRef,
} from "react";
import {
  useDropzone,
  type DropzoneOptions,
  type FileRejection,
} from "react-dropzone";
import useWindowFileDrag from "@opal/hooks/useWindowFileDrag";

/** Where files are dragged: over the drop target, elsewhere over the page, or nowhere. */
export type FileDragState = "over" | "page" | null;

export interface UseFilePickerOptions {
  /** Receives the picked or dropped files that `accept` takes. */
  onFiles: (files: File[]) => void;
  /** The accessible name of the file input, which tests also select it by. */
  inputLabel?: string;
  disabled?: boolean;
  /** @default true */
  multiple?: boolean;
  /** The file types to take, as MIME types mapped to extensions. @default all */
  accept?: DropzoneOptions["accept"];
  /** Receives the files that `accept` or `multiple` refuses. */
  onRejected?: (rejections: FileRejection[]) => void;
  /** A drop or pick with a refused file takes none of its files. @default false */
  allOrNothing?: boolean;
  /** A paste of files on the drop target takes them too. @default true */
  paste?: boolean;
  /**
   * Also report a drag anywhere over the page as `drag === "page"`, so a drop
   * target can show itself before the pointer reaches it. @default false
   */
  trackPageDrag?: boolean;
}

export interface UseFilePickerReturn {
  /** Props for an element that takes dropped files. */
  getRootProps: ReturnType<typeof useDropzone>["getRootProps"];
  /** The element `getRootProps` was spread on. */
  rootRef: RefObject<HTMLElement | null>;
  /** The hidden file input. Render it once, so callers need no raw `<input>`. */
  fileInput: ReactElement;
  /** Opens the file picker, for example from a menu item. */
  openFilePicker: () => void;
  /** Where files are dragged. `"page"` only with `trackPageDrag`. */
  drag: FileDragState;
  /** The file picker of the operating system is open. */
  isFileDialogActive: boolean;
}

/** A file picker and drop target that any control can open. */
export default function useFilePicker({
  onFiles,
  inputLabel,
  disabled = false,
  multiple = true,
  accept,
  onRejected,
  allOrNothing = false,
  paste = true,
  trackPageDrag = false,
}: UseFilePickerOptions): UseFilePickerReturn {
  // `useDropzone` reads dropped files asynchronously, and the control can
  // become disabled before they arrive.
  const disabledRef = useRef(disabled);
  useEffect(() => {
    disabledRef.current = disabled;
  }, [disabled]);
  const {
    getRootProps,
    getInputProps,
    open,
    isDragActive,
    isFileDialogActive,
    rootRef,
  } = useDropzone({
    multiple,
    disabled,
    accept,
    noClick: true,
    noKeyboard: true,
    noPaste: !paste,
    onDrop: (files, rejections) => {
      if (disabledRef.current) return;
      if (rejections.length > 0) {
        onRejected?.(rejections);
        if (allOrNothing) return;
      }
      if (files.length > 0) onFiles(files);
    },
  });
  const filesDragged = useWindowFileDrag(trackPageDrag && !disabled);

  return {
    getRootProps,
    rootRef,
    fileInput: createElement(
      "input",
      // An undefined label would replace the default one of `useDropzone`.
      getInputProps(
        inputLabel === undefined ? {} : { "aria-label": inputLabel }
      )
    ),
    openFilePicker: open,
    drag: isDragActive ? "over" : filesDragged ? "page" : null,
    isFileDialogActive,
  };
}
