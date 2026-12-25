"use client";

import {
  useCallback,
  useEffect,
  type ClipboardEvent,
  type FocusEvent,
  type KeyboardEvent,
  type SyntheticEvent,
} from "react";
import { PasteTiles, TaskBoxes } from "@/lib/chat/components";
import { MENTION_TRIGGER } from "@/lib/chat/mentions";
import { firstStrongTextDir } from "@/lib/rehypeDirection";
import type { MentionMenu } from "@/lib/chat/hooks";
import type { UseEntryPickerResult } from "@/lib/skills/hooks";
import type { UseContentEditableReturn } from "@/hooks/useContentEditable";
import EntryPickerPopover from "@/sections/input/EntryPickerPopover";

export interface RichPromptEditableProps {
  /** The editor state, from `useContentEditable`. */
  editor: UseContentEditableReturn;
  /** The `/` menu, from `useMentionMenu`. Without it, `/` is plain text. */
  menu?: MentionMenu;
  /** The `{{` menu, from `usePlaceholderMenu`. Without it, `{{` is plain
   * text. */
  placeholderMenu?: UseEntryPickerResult;
  disabled?: boolean;
  /** False keeps the text as it is without the disabled look. */
  editable?: boolean;
  placeholder: string;
  /** The placeholder that assistive technology reads, when it differs. */
  ariaPlaceholder?: string;
  ariaLabel: string;
  id?: string;
  className?: string;
  "data-testid"?: string;
  /** Without it, the keys go to the tiles (`editor.handleTileKeyDown`). An
   * open `/` menu takes its keys before this handler runs. */
  onKeyDown?: (event: KeyboardEvent<HTMLDivElement>) => void;
  /** Runs after the editor and the menu read the input. */
  onInput?: (event: SyntheticEvent<HTMLDivElement>) => void;
  onPaste?: (event: ClipboardEvent<HTMLDivElement>) => void;
  onFocus?: () => void;
  onBlur?: (event: FocusEvent<HTMLDivElement>) => void;
  /** Opens the page where the user manages skills, from the menu. */
  onManageSkills?: () => void;
}

/** The text area of every prompt input: the chat input, the input bars and
 * the prompt fields of forms. It shows mention tiles, paste tiles and task
 * boxes, and opens the `/` menu. The caller owns the frame around it. */
export default function RichPromptEditable({
  editor,
  menu,
  placeholderMenu,
  disabled = false,
  editable = !disabled,
  placeholder,
  ariaPlaceholder,
  ariaLabel,
  id,
  className,
  "data-testid": testId,
  onKeyDown,
  onInput,
  onPaste,
  onFocus,
  onBlur,
  onManageSkills,
}: RichPromptEditableProps) {
  const {
    ref,
    message,
    handleInput,
    handleTileKeyDown,
    handleCopy,
    handleCut,
    handleTileMouseDown,
    handleTileClick,
    handleCompositionStart,
    handleCompositionEnd,
    taskBoxes,
    toggleTask,
    pasteTiles,
    tilePopover,
    removeTile,
    updateTileText,
    expandTile,
    dismissTilePopover,
  } = editor;
  const picker = menu?.picker;
  const resetPicker = picker?.reset;
  const pickerInput = picker?.onInput;
  const menuFocus = menu?.onInputFocus;
  const resetPlaceholders = placeholderMenu?.reset;
  const placeholderInput = placeholderMenu?.onInput;

  useEffect(() => {
    if (message) return;
    resetPicker?.();
    resetPlaceholders?.();
  }, [message, resetPicker, resetPlaceholders]);

  const handleEditableInput = useCallback(
    (event: SyntheticEvent<HTMLDivElement>) => {
      handleInput(event);
      pickerInput?.(event);
      placeholderInput?.(event);
      onInput?.(event);
    },
    [handleInput, pickerInput, placeholderInput, onInput]
  );
  const handleFocus = useCallback(() => {
    menuFocus?.();
    onFocus?.();
  }, [menuFocus, onFocus]);

  return (
    <>
      <div
        ref={ref}
        id={id}
        role="textbox"
        aria-label={ariaLabel}
        contentEditable={editable}
        // Direction follows what the user types. While empty it follows the
        // placeholder so its punctuation sits on the correct side in every
        // locale.
        dir={message ? "auto" : (firstStrongTextDir(placeholder) ?? "auto")}
        suppressContentEditableWarning
        onPaste={onPaste}
        onCopy={handleCopy}
        onCut={handleCut}
        onMouseDown={handleTileMouseDown}
        onClick={handleTileClick}
        onFocus={handleFocus}
        onBlur={onBlur}
        onInput={handleEditableInput}
        onCompositionStart={handleCompositionStart}
        onCompositionEnd={handleCompositionEnd}
        onKeyDown={onKeyDown ?? handleTileKeyDown}
        className={className}
        tabIndex={disabled ? -1 : 0}
        aria-multiline={true}
        aria-disabled={disabled}
        aria-placeholder={ariaPlaceholder ?? placeholder}
        data-placeholder={placeholder}
        data-empty={!message ? "" : undefined}
        data-testid={testId}
      />
      <TaskBoxes boxes={taskBoxes} onToggle={toggleTask} disabled={disabled} />
      <PasteTiles
        tiles={pasteTiles}
        openTile={tilePopover?.tile ?? null}
        onRemove={removeTile}
        onTextChange={updateTileText}
        onExpand={expandTile}
        onDismiss={dismissTilePopover}
        disabled={disabled}
      />
      {picker && (
        <EntryPickerPopover
          open={picker.open}
          anchorRect={picker.anchorRect}
          query={picker.query}
          sections={picker.sections}
          onSelect={picker.onSelect}
          onEscape={picker.onEscape}
          onDismiss={picker.reset}
          trigger={MENTION_TRIGGER}
          onManageSkills={onManageSkills}
        />
      )}
      {placeholderMenu && (
        <EntryPickerPopover
          open={placeholderMenu.open}
          anchorRect={placeholderMenu.anchorRect}
          query={placeholderMenu.query}
          sections={placeholderMenu.sections}
          onSelect={placeholderMenu.onSelect}
          onEscape={placeholderMenu.onEscape}
          onDismiss={placeholderMenu.reset}
          trigger="{{"
        />
      )}
    </>
  );
}
