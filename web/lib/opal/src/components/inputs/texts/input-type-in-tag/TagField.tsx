"use client";

import "@opal/components/inputs/shared.css";
// The inner field reuses InputTypeIn's .opal-input-field styling.
import "@opal/components/inputs/texts/input-type-in/styles.css";
import "@opal/components/inputs/texts/input-type-in-tag/styles.css";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { Button, Tag, TAG_REMOVE_ATTR, Text } from "@opal/components";
import { SvgX } from "@opal/icons";
import { useOpalStrings } from "@opal/strings";
import { mergeRefs } from "@opal/utils";
import useFocusOnMount from "@opal/hooks/useFocusOnMount";
import {
  InputContainer,
  InputTitleLine,
} from "@opal/components/inputs/container";
import {
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

interface TagItem {
  id: string;
  label: string;

  /** Leading icon on the tag. */
  icon?: IconFunctionComponent;

  /** Shows the warning indicator on the tag. */
  error?: boolean;

  /**
   * The tag cannot be removed: it has no remove button, and the keyboard
   * walk skips it.
   */
  locked?: boolean;
}

/** The props every chips-in-input field exposes to its callers. */
interface TagFieldBaseProps {
  /** Tags rendered before the text input. */
  tags: TagItem[];

  onRemoveTag: (id: string) => void;

  /** Controlled input text. */
  value: string;

  onChange: (value: string) => void;

  placeholder?: string;

  /**
   * Wrapper chrome variant. `"internal"` is the borderless Figma
   * `Style=Subtle` look.
   */
  variant?: "primary" | "internal" | "error";

  /** Dims the field, disables the input, hides the remove and clear buttons. */
  disabled?: boolean;

  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;

  /** Leading icon. */
  icon?: IconFunctionComponent;

  /** Renders the clear action button (Figma `Clear`). */
  onClear?: () => void;

  /** Tag rows the field is tall enough to show before it grows. */
  minRows?: number;

  /**
   * Tag rows the field grows to before the chips scroll inside it. The
   * text input (or the button trigger) is the last row, so a new chip
   * scrolls it into view.
   */
  maxRows?: number;

  /** Focuses the text input on mount. */
  focusOnMount?: boolean;
}

/** The hooks a select needs to mount its dropdown on the field. */
interface TagFieldProps extends TagFieldBaseProps {
  /** Receives the wrapper element (a select's floating reference). */
  rootRef?: (node: HTMLDivElement | null) => void;

  /** The list this field opens is open: it keeps its focused border. */
  open?: boolean;

  /** The text input, when the caller must focus or read it. */
  inputRef?: React.Ref<HTMLInputElement>;

  /**
   * Runs before the field's own Enter and Backspace handling. Calling
   * `preventDefault` claims the key. Read-only, it receives the wrapper's
   * own key events instead.
   */
  onInputKeyDown?: (event: React.KeyboardEvent<HTMLElement>) => void;

  /** Enter with non-empty trimmed text, unless `onInputKeyDown` claimed it. */
  onEnter?: (trimmed: string) => void;

  onInputFocus?: () => void;

  onInputClick?: () => void;

  /** A double click anywhere on the field but its buttons. */
  onInputDoubleClick?: () => void;

  /** Extra attributes on the text input (a select's combobox aria). */
  inputAriaProps?: React.AriaAttributes & { role?: React.AriaRole };

  /** Trailing controls before the clear button (a select's chevron and dropdown). */
  children?: React.ReactNode;

  /** A control after the clear button, so it keeps its place as the clear
   * button comes and goes (an upload's select button). */
  trailingAction?: React.ReactNode;

  /**
   * No text input: the chips are the whole field (a select's button
   * trigger). A focusable combobox element takes the aria and the key
   * events the input would have, and shows `placeholder` while there are
   * no tags. Chips stay removable.
   */
  readOnly?: boolean;

  /** The read-only trigger element, when the caller must focus it. */
  triggerRef?: React.Ref<HTMLDivElement>;
}

// ---------------------------------------------------------------------------
// TagField
// ---------------------------------------------------------------------------

/**
 * The chips-in-input chrome (Figma `Input/Tags`) that `InputTypeInTag` and
 * `InputMultiSelect` share: `Tag`s inline with a text input on the
 * `.opal-input` chrome. Backspace on an empty input arms the last tag, and
 * Backspace or Delete on an armed tag removes it. Internal to Opal.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too, so every field built on it gets them.
 */
function TagField({
  tags,
  onRemoveTag,
  value,
  onChange,
  placeholder,
  variant = "primary",
  disabled: disabledProp,
  tooltip,
  icon: Icon,
  onClear,
  minRows = 1,
  maxRows = 2,
  focusOnMount = false,
  rootRef,
  open = false,
  inputRef: inputRefProp,
  onInputKeyDown,
  onEnter,
  onInputFocus,
  onInputClick,
  onInputDoubleClick,
  inputAriaProps,
  children,
  trailingAction,
  readOnly = false,
  triggerRef: triggerRefProp,
}: TagFieldProps) {
  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const ownRootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const triggerRef = useRef<HTMLDivElement>(null);
  const tagsRef = useRef<HTMLDivElement>(null);
  // Mount only: later prop changes must not steal focus back.
  const [focusInitially] = useState(focusOnMount && !disabled);
  const focusOnMountRef = useFocusOnMount<HTMLElement>(focusInitially);
  const setInputRef = useMemo(
    () => mergeRefs(inputRef, inputRefProp, focusOnMountRef),
    [inputRefProp, focusOnMountRef]
  );
  const setTriggerRef = useMemo(
    () => mergeRefs(triggerRef, triggerRefProp, focusOnMountRef),
    [triggerRefProp, focusOnMountRef]
  );

  // Read-only, the combobox element is the focusable field. Disabled, a
  // click must not move focus into the field.
  const focusField = useCallback(() => {
    if (disabled) return;
    (readOnly ? triggerRef.current : inputRef.current)?.focus();
  }, [disabled, readOnly]);

  const setRootRef = useCallback(
    (node: HTMLDivElement | null) => {
      ownRootRef.current = node;
      rootRef?.(node);
    },
    [rootRef]
  );

  // A new chip lands on the last row, next to the input or the trigger.
  // Past `maxRows` that row is below the fold, so follow it. Removals keep
  // the scroll position: the chip the user is looking at must not move.
  const prevTagCount = useRef(tags.length);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the chip list to the newest chip after the DOM grows
  useEffect(() => {
    const grew = tags.length > prevTagCount.current;
    prevTagCount.current = tags.length;
    const tagsElement = tagsRef.current;
    if (!grew || !tagsElement) return;
    tagsElement.scrollTop = tagsElement.scrollHeight;
  }, [tags.length]);

  // The chips' remove buttons, in order.
  function removeButtons(): HTMLButtonElement[] {
    return Array.from(
      ownRootRef.current?.querySelectorAll<HTMLButtonElement>(
        `[${TAG_REMOVE_ATTR}]`
      ) ?? []
    );
  }

  // Backspace with nothing to delete in the field arms the last chip: its
  // remove button takes focus, so the next Backspace removes it.
  function armLastTag(event: React.KeyboardEvent<HTMLElement>) {
    if (event.key !== "Backspace" || tags.length === 0) return;
    event.preventDefault();
    removeButtons().at(-1)?.focus();
  }

  // The button trigger has no text: Backspace or ArrowLeft arms the last
  // chip directly.
  function handleTriggerKeyDown(event: React.KeyboardEvent<HTMLElement>) {
    onInputKeyDown?.(event);
    if (event.defaultPrevented) return;
    if (event.key === "ArrowLeft" && tags.length > 0) {
      event.preventDefault();
      removeButtons().at(-1)?.focus();
      return;
    }
    armLastTag(event);
  }

  function handleInputKeyDown(event: React.KeyboardEvent<HTMLInputElement>) {
    // During IME composition, Enter confirms the candidate and Backspace
    // edits the composition. Neither may add or arm tags.
    if (event.nativeEvent.isComposing) return;

    onInputKeyDown?.(event);
    if (event.defaultPrevented) return;

    if (event.key === "Enter") {
      // Never submit an enclosing form.
      event.preventDefault();
      event.stopPropagation();
      const trimmed = value.trim();
      if (trimmed) onEnter?.(trimmed);
      return;
    }
    if (value === "") armLastTag(event);
    // ArrowLeft with the caret at the start walks back onto the chips.
    if (
      event.key === "ArrowLeft" &&
      tags.length > 0 &&
      event.currentTarget.selectionStart === 0 &&
      event.currentTarget.selectionEnd === 0
    ) {
      event.preventDefault();
      removeButtons().at(-1)?.focus();
    }
  }

  // Backspace/Delete on an armed remove button deletes its tag. Enter and
  // Space already work as native button activation.
  // Removing from the keyboard then arms the chip before the removed one,
  // so holding Backspace clears chips one by one; with none left, focus
  // returns to the field.
  function handleRootKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    // Escape on a control in the field (a chip, the clear button, a
    // chevron) returns focus to the field, even when a tooltip or popover
    // consumed the key to close itself.
    if (
      event.key === "Escape" &&
      target !== inputRef.current &&
      target !== triggerRef.current
    ) {
      focusField();
      return;
    }
    if (!target.hasAttribute(TAG_REMOVE_ATTR)) return;
    const buttons = removeButtons();
    const index = buttons.indexOf(target as HTMLButtonElement);
    // The arrows walk the chips; Right off the last one returns to the
    // field. Tab is free to leave the field, since chips are not stops.
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      buttons[index - 1]?.focus();
      return;
    }
    if (event.key === "ArrowRight") {
      event.preventDefault();
      const next = buttons[index + 1];
      if (next) next.focus();
      else focusField();
      return;
    }
    if (event.key !== "Backspace" && event.key !== "Delete") return;
    event.preventDefault();
    target.click();
    requestAnimationFrame(() => {
      const previous = index > 0 ? removeButtons()[index - 1] : undefined;
      if (previous) previous.focus();
      else focusField();
    });
  }

  return (
    <InputTooltip tooltip={tooltip}>
      <InputContainer
        ref={setRootRef}
        className="opal-input-type-in-tag"
        variant={disabled ? "disabled" : variant}
        open={open}
        grows
        data-read-only={readOnly || undefined}
        onKeyDown={handleRootKeyDown}
        onClick={focusField}
        // Anywhere on the field but its buttons (a tag's ×, the clear button).
        onDoubleClick={(event) => {
          if (disabled || !onInputDoubleClick) return;
          if ((event.target as Element).closest("button")) return;
          onInputDoubleClick();
        }}
      >
        <InputTitleLine icon={Icon} grows>
          <div
            ref={tagsRef}
            className="opal-input-type-in-tag-tags"
            style={
              {
                "--opal-input-type-in-tag-rows": minRows,
                "--opal-input-type-in-tag-max-rows": Math.max(maxRows, minRows),
              } as React.CSSProperties
            }
          >
            {tags.map((tag) => (
              <Tag
                key={tag.id}
                title={tag.label}
                icon={tag.icon}
                error={tag.error}
                disabled={disabled}
                removeInTabOrder={false}
                onRemove={
                  tag.locked
                    ? undefined
                    : () => {
                        onRemoveTag(tag.id);
                        focusField();
                      }
                }
              />
            ))}
            {readOnly ? (
              <div
                ref={setTriggerRef}
                role="combobox"
                tabIndex={disabled ? -1 : 0}
                className="opal-input-type-in-tag-trigger"
                aria-label={placeholder}
                {...inputAriaProps}
                // Named here as well as in the spread: the combobox role
                // requires them, and the caller's spread is opaque to lint.
                aria-expanded={inputAriaProps?.["aria-expanded"] ?? false}
                aria-controls={inputAriaProps?.["aria-controls"]}
                aria-disabled={disabled || undefined}
                onFocus={disabled ? undefined : onInputFocus}
                onClick={disabled ? undefined : onInputClick}
                onKeyDown={disabled ? undefined : handleTriggerKeyDown}
              >
                {tags.length === 0 && placeholder && (
                  <Text font="main-ui-muted" color="text-02">
                    {placeholder}
                  </Text>
                )}
              </div>
            ) : (
              /* raw-ok: nesting InputTypeIn double-pads the composite chrome, so the inner field reuses InputTypeIn's .opal-input-field styling directly */
              <input
                ref={setInputRef}
                type="text"
                // dir="auto": typed text decides the direction, as in InputTypeIn.
                dir="auto"
                className="opal-input-field opal-input-type-in-tag-field"
                disabled={disabled}
                value={value}
                onChange={(event) => onChange(event.target.value)}
                onFocus={onInputFocus}
                onClick={onInputClick}
                onKeyDown={handleInputKeyDown}
                placeholder={placeholder}
                aria-label={placeholder}
                {...inputAriaProps}
              />
            )}
          </div>
        </InputTitleLine>
        {children}
        {/* The clear action is the field's last control, but for a
      trailingAction. */}
        {onClear !== undefined && !disabled && (
          <Button
            prominence="tertiary"
            icon={SvgX}
            size="sm"
            tooltip={strings.clear}
            aria-label={strings.clear}
            onClick={(event) => {
              event.stopPropagation();
              onClear();
            }}
          />
        )}
        {trailingAction}
      </InputContainer>
    </InputTooltip>
  );
}

export { TagField, type TagFieldBaseProps, type TagFieldProps, type TagItem };
