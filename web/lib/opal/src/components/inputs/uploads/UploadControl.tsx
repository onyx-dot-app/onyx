"use client";

import "@opal/components/inputs/shared.css";
import "@opal/components/inputs/uploads/styles.css";
import React, { useRef } from "react";
import { Button } from "@opal/components/buttons/button/components";
import { Text } from "@opal/components/text/components";
import { SvgImport, SvgX } from "@opal/icons";
import {
  InputContainer,
  InputTitleLine,
} from "@opal/components/inputs/container";
import { noProp } from "@opal/utils";
import { useOpalStrings } from "@opal/strings";
import useUploadTarget from "@opal/components/inputs/uploads/useUploadTarget";
import type { InputVariants, RichStr } from "@opal/types";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

/** The props every upload input takes, whatever it holds. */
export interface UploadBaseProps {
  /** Visual state, as on the other inputs. @default "primary" */
  variant?: InputVariants;
  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
  /** Shown while nothing is uploaded. Accepts `markdown()`. */
  placeholder?: string | RichStr;
  /** The control's id, so a `<label htmlFor>` names it and opens it. */
  id?: string;
  /** Submitted with the hidden file input. */
  name?: string;
  /** Called when focus leaves the control (not when the picker takes it). */
  onBlur?: (event: React.FocusEvent<HTMLElement>) => void;
  "data-testid"?: string;
  /**
   * The file picker's filter, as the HTML `accept` attribute
   * (`"application/json,.json"`). A dropped file must match it too.
   */
  accept?: string;
  /** Rejects a file larger than this many kilobytes. */
  maxSizeKb?: number;
  /** Called when a file is rejected for its size. */
  onFileSizeExceeded?: (args: { file: File; maxSizeKb: number }) => void;
}

type UploadControlProps = UploadBaseProps & {
  /** What the control shows while it holds a value; `null` while empty. */
  label: string | null;
  /** Shown while empty, the caller's or the input's own default. */
  placeholder: string | RichStr;
  /** The copy while files are dragged and the control is empty. */
  dropToAdd: string;
  /** The copy while files are dragged over the control and it holds a value. */
  dropOverValue: string;
  /** The trailing button's text; it opens the file picker. */
  selectLabel: string;
  /** Receives the picked or dropped files that pass `accept` and the size limit. */
  onFiles: (files: File[]) => void;
  /** Clears the value: the ×, or Delete or Backspace on the control. */
  onClear: () => void;
  /** Receives a paste without files on the focused control, for an input
   * that takes text. */
  onPasteText?: (text: string) => void;
};

/**
 * `InputSingleUpload`'s control: the input chrome with no caret, showing one
 * value's label. A click focuses it, so a copied file can be pasted; a double
 * click (or Enter or Space) opens the file picker, and a file can be dropped
 * on it (see `useUploadTarget`). The select button at the end also opens the
 * picker. With a value, the × before it, or Delete or Backspace, clears it.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` sets the
 * `"disabled"` variant and its `disabledTooltip` applies too.
 */
export default function UploadControl({
  variant: variantProp = "primary",
  tooltip,
  id,
  name,
  onBlur,
  accept,
  maxSizeKb,
  onFileSizeExceeded,
  label,
  placeholder,
  dropToAdd,
  dropOverValue,
  selectLabel,
  onFiles,
  onClear,
  onPasteText,
  ...rest
}: UploadControlProps) {
  const strings = useOpalStrings();
  const variant: InputVariants = useInputDisabled(false)
    ? "disabled"
    : variantProp;
  const triggerRef = useRef<HTMLButtonElement>(null);
  const isNonEditable = variant === "disabled" || variant === "readOnly";
  const hasValue: boolean = label !== null;
  const { getRootProps, drag, fileInput, openFilePicker, pickerOpenRef } =
    useUploadTarget({
      multiple: false,
      disabled: isNonEditable,
      name,
      accept,
      maxSizeKb,
      onFileSizeExceeded,
      onFiles,
      onPasteText,
      focusTarget: () => triggerRef.current?.focus(),
    });

  // Over the page, a held value keeps its label; over the control, the copy
  // says what a drop does to it.
  const shownLabel: string | null =
    drag === null
      ? label
      : !hasValue
        ? dropToAdd
        : drag === "over"
          ? dropOverValue
          : label;

  return (
    <InputTooltip tooltip={tooltip}>
      <div
        {...getRootProps({ className: "opal-input-upload" })}
        data-drag={drag ?? undefined}
      >
        {fileInput}
        <InputContainer
          variant={variant}
          // Focus moving to the picker is not the user leaving the field.
          onFieldBlur={(e) => {
            if (!pickerOpenRef.current) onBlur?.(e);
          }}
        >
          {/* The whole field picks files, as a button a label can point at;
        the × beside it is its own button. Its name is the label, else its
        text. Enter and Space open the picker, as on any button. */}
          {/* oxlint-disable-next-line jsx-a11y/control-has-associated-label -- its text is the label inside InputTitleLine; an aria-label would override the <label> name */}
          <button
            id={id}
            type="button"
            disabled={isNonEditable}
            data-testid={rest["data-testid"]}
            className="opal-input-upload-trigger"
            // A click only focuses, as some browsers do not focus a clicked
            // button, so a copied file can be pasted next.
            onClick={() => triggerRef.current?.focus()}
            onDoubleClick={openFilePicker}
            ref={triggerRef}
            onKeyDown={(e) => {
              // Enter and Space open the picker: the click they would send
              // only focuses.
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                openFilePicker();
                return;
              }
              // Delete or Backspace clears the value, as the × does.
              if (e.key !== "Delete" && e.key !== "Backspace") return;
              if (!hasValue) return;
              e.preventDefault();
              onClear();
            }}
          >
            <InputTitleLine icon={SvgImport} iconMuted>
              <span
                className="opal-input-upload-label"
                data-placeholder={shownLabel === null ? true : undefined}
              >
                <Text
                  as="p"
                  font={
                    drag !== null
                      ? "main-ui-action"
                      : shownLabel === null
                        ? "main-ui-muted"
                        : "main-ui-body"
                  }
                  color="inherit"
                  maxLines={1}
                >
                  {shownLabel ?? placeholder}
                </Text>
              </span>
            </InputTitleLine>
          </button>
          {hasValue && !isNonEditable && drag === null && (
            <Button
              icon={SvgX}
              onClick={(event) =>
                noProp(() => {
                  onClear();
                  // The × goes with the value, so focus returns to the control.
                  triggerRef.current?.focus();
                })(event)
              }
              type="button"
              prominence="tertiary"
              size="sm"
              tooltip={strings.clearFile}
              aria-label={strings.clearFile}
            />
          )}
          <Button
            onClick={noProp(openFilePicker)}
            type="button"
            prominence="secondary"
            size="sm"
            disabled={isNonEditable}
          >
            {selectLabel}
          </Button>
        </InputContainer>
      </div>
    </InputTooltip>
  );
}
