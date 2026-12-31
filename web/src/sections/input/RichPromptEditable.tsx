"use client";

import { useEffect, type HTMLAttributes } from "react";
import { PasteTiles, TaskBoxes } from "@/lib/chat/components";
import { MENTION_TRIGGER, PLACEHOLDER_TRIGGER } from "@/lib/chat/mentions";
import { firstStrongTextDir } from "@/lib/rehypeDirection";
import type { MentionMenu } from "@/lib/chat/hooks";
import type { UseEntryPickerResult } from "@/lib/skills/hooks";
import type { UseContentEditableReturn } from "@/hooks/useContentEditable";
import EntryPickerPopover from "@/sections/input/EntryPickerPopover";

/** The handlers run after the editor's and the menus' own. `onKeyDown`
 * replaces `editor.handleTileKeyDown`; an open menu takes its keys first. */
export interface RichPromptEditableProps extends Pick<
  HTMLAttributes<HTMLDivElement>,
  | "id"
  | "className"
  | "onKeyDown"
  | "onInput"
  | "onPaste"
  | "onFocus"
  | "onBlur"
> {
  /** The editor state, from `useContentEditable`. */
  editor: UseContentEditableReturn;
  /** The `/` menu, from `useMentionMenu`. Without it, `/` is plain text. */
  menu?: MentionMenu;
  /** The `{{` menu, from `usePlaceholderMenu`. */
  placeholderMenu?: UseEntryPickerResult;
  disabled?: boolean;
  /** False keeps the text as it is without the disabled look. */
  editable?: boolean;
  placeholder: string;
  ariaLabel: string;
  "data-testid"?: string;
  /** Opens the page where the user manages skills, from the menu. */
  onManageSkills?: () => void;
}

/** The text area of every prompt input: the chat input, the input bars and
 * the prompt fields of forms. It shows mention tiles, paste tiles and task
 * boxes, and opens the menus. The caller owns the frame around it. */
export default function RichPromptEditable({
  editor,
  menu,
  placeholderMenu,
  disabled = false,
  editable = !disabled,
  placeholder,
  ariaLabel,
  onKeyDown,
  onInput,
  onFocus,
  onManageSkills,
  ...props
}: RichPromptEditableProps) {
  const { ref, message, ...field } = editor;
  const picker = menu?.picker;
  const resetPicker = picker?.reset;
  const resetPlaceholders = placeholderMenu?.reset;
  useEffect(() => {
    if (message) return;
    resetPicker?.();
    resetPlaceholders?.();
  }, [message, resetPicker, resetPlaceholders]);

  return (
    <>
      <div
        {...props}
        ref={ref}
        role="textbox"
        aria-label={ariaLabel}
        contentEditable={editable}
        // Direction follows what the user types. While empty it follows the
        // placeholder so its punctuation sits on the correct side in every
        // locale.
        dir={message ? "auto" : (firstStrongTextDir(placeholder) ?? "auto")}
        suppressContentEditableWarning
        onCopy={field.handleCopy}
        onCut={field.handleCut}
        onMouseDown={field.handleTileMouseDown}
        onClick={field.handleTileClick}
        onFocus={(event) => {
          menu?.onInputFocus();
          onFocus?.(event);
        }}
        onInput={(event) => {
          field.handleInput(event);
          picker?.onInput(event);
          placeholderMenu?.onInput(event);
          onInput?.(event);
        }}
        onCompositionStart={field.handleCompositionStart}
        onCompositionEnd={field.handleCompositionEnd}
        onKeyDown={onKeyDown ?? field.handleTileKeyDown}
        tabIndex={disabled ? -1 : 0}
        aria-multiline={true}
        aria-disabled={disabled}
        aria-placeholder={placeholder}
        data-placeholder={placeholder}
        data-empty={!message ? "" : undefined}
      />
      <TaskBoxes
        boxes={field.taskBoxes}
        onToggle={field.toggleTask}
        disabled={disabled}
      />
      <PasteTiles
        tiles={field.pasteTiles}
        openTile={field.tilePopover?.tile ?? null}
        onRemove={field.removeTile}
        onTextChange={field.updateTileText}
        onExpand={field.expandTile}
        onDismiss={field.dismissTilePopover}
        disabled={disabled}
      />
      {picker && (
        <EntryPickerPopover
          {...picker}
          onDismiss={picker.reset}
          trigger={MENTION_TRIGGER}
          onManageSkills={onManageSkills}
        />
      )}
      {placeholderMenu && (
        <EntryPickerPopover
          {...placeholderMenu}
          onDismiss={placeholderMenu.reset}
          trigger={PLACEHOLDER_TRIGGER}
        />
      )}
    </>
  );
}
