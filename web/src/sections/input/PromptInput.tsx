"use client";

import "@opal/components/inputs/texts/input-type-in/styles.css";
import "@opal/components/inputs/texts/input-text-area/styles.css";
import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Text } from "@opal/components";
import { useTranslations } from "next-intl";
import { InputContainer } from "@opal/components/inputs/container";
import { useInputDisabled } from "@opal/components/inputs/disabled";
import type { InputVariants } from "@opal/types";
import { cn } from "@opal/utils";
import { useContentEditable } from "@/hooks/useContentEditable";
import { mentionKey, textMentions, wordMentions } from "@/lib/chat/mentions";
import type { ComposedMention, Mention, PlacedMention } from "@/lib/chat/types";
import { useIntegrationsById } from "@/lib/integrations/hooks";
import { useMentionMenu, usePlaceholderMenu } from "@/lib/chat/hooks";
import { setMentionTileWarning, tileMention } from "@/lib/richInputTile";
import {
  placeholderCheck,
  placeholderEntries,
  previewPlaceholder,
  type PlaceholderScope,
} from "@/lib/agents/promptPlaceholders";
import { usePlaceholderValues } from "@/lib/agents/hooks";
import RichPromptEditable from "@/sections/input/RichPromptEditable";

// The line height of `.opal-input-field` text, and its padding above and
// below the text.
const LINE_HEIGHT_PX = 20;
const FIELD_PADDING_Y_PX = 4;

const NO_INTEGRATION_IDS: readonly number[] = [];
// The gap between a placeholder and its tooltip, as an Opal `Tooltip` keeps.
const TOOLTIP_OFFSET_PX = 4;

/** The marks of the placeholder that holds `mark`, from `{{` to `}}`. A line
 * break inside the braces is a `<br>` between two marks. */
function placeholderMarks(mark: HTMLElement): HTMLElement[] {
  const isMark = (node: Node | null): node is HTMLElement =>
    node instanceof HTMLElement && node.matches('[data-md~="placeholder"]');
  const step = (node: Node, forward: boolean): Node | null => {
    let next = forward ? node.nextSibling : node.previousSibling;
    while (next instanceof HTMLBRElement) {
      next = forward ? next.nextSibling : next.previousSibling;
    }
    return next;
  };
  const opens = (node: HTMLElement) => node.matches('[data-md~="open"]');
  const closes = (node: HTMLElement) => node.matches('[data-md~="close"]');
  let first = mark;
  while (!opens(first)) {
    const previous = step(first, false);
    if (!isMark(previous)) break;
    first = previous;
  }
  const marks = [first];
  let last = first;
  while (!closes(last) || last === first) {
    const next = step(last, true);
    if (!isMark(next)) break;
    marks.push(next);
    last = next;
  }
  return marks;
}

export interface PromptInputProps {
  value: string;
  /** The picks to show as tiles. A form that saves its picks passes them;
   * without them, each `/name` of a skill or integration in `value` shows
   * as a tile, and the text alone holds the picks. */
  mentions?: readonly ComposedMention[];
  /** The text, with a `/name` for each tile, and the tiles in text order. */
  onChange: (text: string, mentions: PlacedMention[]) => void;
  onBlur?: () => void;
  placeholder: string;
  /** Defaults to the placeholder. */
  ariaLabel?: string;
  /** Other people's chats use this prompt. A skill tile warns when some
   * users of the organization do not have the skill. */
  shared?: boolean;
  /** Marks each `{{name}}` token that this prompt fills in, and warns on
   * the others. Without it, `{{name}}` is plain text. */
  placeholders?: PlaceholderScope;
  /** The integrations the `/` menu offers after the skills, by id. */
  integrationIds?: readonly number[];
  variant?: InputVariants;
  /** Lines of text before the field grows. */
  rows?: number;
  /** Lines of text before the field scrolls. */
  maxRows?: number;
  /** Slot pinned to the top-right inside the field. */
  rightSection?: ReactNode;
  id?: string;
  "data-testid"?: string;
}

/** A prompt field for forms, with the editor of the chat input: the `/` menu
 * puts a skill or an integration in the text as a tile. Instructions keep
 * only their text, so their tiles come back from it; a form that also saves
 * the picks passes `mentions`. */
export default function PromptInput({
  value,
  mentions,
  onChange,
  onBlur,
  placeholder,
  ariaLabel,
  shared = false,
  placeholders,
  integrationIds = NO_INTEGRATION_IDS,
  variant: variantProp = "primary",
  rows = 4,
  maxRows = 12,
  rightSection,
  id,
  "data-testid": testId,
}: PromptInputProps) {
  const variant: InputVariants = useInputDisabled(false)
    ? "disabled"
    : variantProp;
  const disabled = variant === "disabled" || variant === "readOnly";
  const wrapperRef = useRef<HTMLDivElement>(null);
  const placeholderValues = usePlaceholderValues(placeholders !== undefined);
  const checkPlaceholder = useMemo(
    () => placeholders && placeholderCheck(placeholders, placeholderValues),
    [placeholders, placeholderValues]
  );
  const editor = useContentEditable({
    wrapperRef,
    minHeight: rows * LINE_HEIGHT_PX + FIELD_PADDING_Y_PX,
    maxHeight: maxRows * LINE_HEIGHT_PX + FIELD_PADDING_Y_PX,
    pasteTilesEnabled: false,
    disabled,
    autoFocus: false,
    placeholders: checkPlaceholder,
  });
  const integrations = useIntegrationsById(integrationIds);
  const menu = useMentionMenu({
    mentions: editor.mentions,
    insertMentionTile: editor.insertMentionTile,
    integrations,
    builtIns: true,
  });
  const tPlaceholders = useTranslations("chat.input.placeholders");
  const placeholderList = useMemo(
    () =>
      placeholders
        ? placeholderEntries(placeholders, placeholderValues, {
            "{{CURRENT_DATETIME}}": tPlaceholders("currentDatetime"),
            "{{CITATION_GUIDANCE}}": tPlaceholders("citationGuidance"),
            "{{REMINDER_TAG_DESCRIPTION}}": tPlaceholders("reminderTag"),
            "{{DIAGRAM_GUIDANCE}}": tPlaceholders("diagramGuidance"),
          })
        : [],
    [placeholders, placeholderValues, tPlaceholders]
  );
  const placeholderMenu = usePlaceholderMenu({
    placeholders: placeholderList,
    deleteToken: editor.deleteToken,
    insertText: editor.pasteText,
  });
  const [focused, setFocused] = useState(false);
  const t = useTranslations("chat.input.richTile.mentionTile");
  const tMark = useTranslations("chat.input.richTile.placeholderMark");

  // The text the editor holds, to tell its own edits from a new `value`.
  const heldRef = useRef<string | null>(null);
  // The text and tiles last set or reported. Content that the field set
  // itself is no edit of the user, so it is not reported; a change of either
  // the text or the tiles is.
  const reportedRef = useRef<string | null>(null);
  // Content that `setMessage` put in the editor and that its state does not
  // show yet.
  const pendingRef = useRef<string | null>(null);
  const { message, setMessage, ref } = editor;
  const contentKey = (text: string, tiles: readonly Mention[]) =>
    `${tiles.map(mentionKey).join(",")}|${text}`;
  const setContent = (text: string, tiles: readonly ComposedMention[]) => {
    heldRef.current = text;
    setMessage(text, tiles, { focus: false });
    const placed = Array.from(
      ref.current?.querySelectorAll("[data-mention-type]") ?? [],
      tileMention
    ).filter((tile): tile is Mention => tile !== null);
    const key = contentKey(text, placed);
    reportedRef.current = key;
    pendingRef.current =
      key === contentKey(message, editor.mentions) ? null : key;
  };

  // A new `value` from outside the field sets the content. A form that saves
  // its picks gets a tile on each `/name` of a pick, as the backend keeps a
  // pick while its name is in the prompt.
  useEffect(() => {
    if (value === heldRef.current) return;
    setContent(
      value,
      mentions
        ? wordMentions(value, mentions)
        : textMentions(value, menu.entries)
    );
  }, [value, setMessage]);

  // Skills can arrive after the text. While the user is not editing, a
  // text-only field shows the tiles of the names it now knows, and keeps the
  // tiles whose skill is gone, so they can warn.
  useEffect(() => {
    if (mentions || focused || heldRef.current === null) return;
    const tiles = wordMentions(heldRef.current, [
      ...textMentions(heldRef.current, menu.entries),
      ...editor.mentions,
    ]);
    if (tiles.length === editor.mentions.length) return;
    setContent(heldRef.current, tiles);
  }, [menu.entries, focused]);

  useEffect(() => {
    const key = contentKey(message, editor.mentions);
    if (pendingRef.current !== null) {
      if (key === pendingRef.current) pendingRef.current = null;
      return;
    }
    if (key === reportedRef.current) return;
    heldRef.current = message;
    reportedRef.current = key;
    onChange(message, editor.mentions);
  }, [message, editor.mentions, onChange]);

  // The browser would paste rich HTML, whose table cells and list numbers the
  // text loses; the field takes the plain text, as the chat input does.
  const handlePaste = (event: React.ClipboardEvent<HTMLDivElement>) => {
    event.preventDefault();
    const text = event.clipboardData.getData("text/plain");
    if (text) editor.pasteText(text);
  };

  // After the effects that place tiles, so it marks the tiles they made.
  useEffect(() => {
    const root = ref.current;
    if (!root || !menu.skillsLoaded) return;
    const skills = new Map(menu.entries.skills.map((s) => [s.name, s]));
    root
      .querySelectorAll<HTMLElement>('[data-mention-type="skill"]')
      .forEach((tile) => {
        const skill = skills.get(tile.getAttribute("data-mention-name") ?? "");
        setMentionTileWarning(
          tile,
          skill === undefined
            ? t("missingSkill")
            : shared && skill.forEveryone === false
              ? t("skillNotForEveryone")
              : null
        );
      });
  }, [message, editor.mentions, menu.entries, menu.skillsLoaded, shared, t]);

  // The placeholder under the pointer, or under the caret: its marks get a
  // hover background, and a tooltip says what it becomes in the user's chat
  // now. The marks name the tooltip in `aria-describedby`.
  const tipId = useId();
  const activeRef = useRef<{
    marks: HTMLElement[];
    anchor: HTMLElement;
    byCaret: boolean;
  } | null>(null);
  const [placeholderTip, setPlaceholderTip] = useState<{
    text: string;
    left: number;
    top: number;
  } | null>(null);
  const placeholderTitle = (marks: HTMLElement[]): string | null => {
    if (marks[0]?.matches('[data-md~="unknown"]')) {
      return tMark("unknownTooltip");
    }
    const token = marks.map((part) => part.textContent ?? "").join("");
    const preview = previewPlaceholder(token, placeholderValues);
    if (preview === null) return null;
    return preview.kind === "value"
      ? preview.value
      : preview.kind === "empty"
        ? tMark("emptyTooltip")
        : tMark("guidanceTooltip");
  };
  const showTip = (anchor: HTMLElement, marks: HTMLElement[]) => {
    const text = placeholderTitle(marks);
    if (text === null) return setPlaceholderTip(null);
    // Above the part under the pointer: a token can wrap onto two lines.
    const rect = anchor.getBoundingClientRect();
    setPlaceholderTip({
      text,
      left: rect.left + rect.width / 2,
      top: rect.top - TOOLTIP_OFFSET_PX,
    });
  };
  const clearPlaceholder = () => {
    for (const mark of activeRef.current?.marks ?? []) {
      mark.removeAttribute("data-placeholder-hover");
      mark.removeAttribute("aria-describedby");
    }
    activeRef.current = null;
    setPlaceholderTip(null);
  };
  const showPlaceholder = (mark: HTMLElement, byCaret: boolean) => {
    if (activeRef.current?.marks.includes(mark)) return;
    clearPlaceholder();
    const marks = placeholderMarks(mark);
    for (const part of marks) {
      part.setAttribute("data-placeholder-hover", "");
      part.setAttribute("aria-describedby", tipId);
    }
    activeRef.current = { marks, anchor: mark, byCaret };
    showTip(mark, marks);
  };
  const onPointerOver = (event: React.PointerEvent<HTMLDivElement>) => {
    const target = event.target instanceof Element ? event.target : null;
    const mark = target?.closest<HTMLElement>('[data-md~="placeholder"]');
    if (mark) showPlaceholder(mark, false);
    else if (!activeRef.current?.byCaret) clearPlaceholder();
  };
  const onPointerLeave = () => {
    if (!activeRef.current?.byCaret) clearPlaceholder();
  };
  // The keyboard path: a caret in a placeholder shows its preview.
  useEffect(() => {
    if (!placeholders) return;
    const onSelection = () => {
      const root = ref.current;
      const selection = window.getSelection();
      const node = selection?.isCollapsed ? selection.anchorNode : null;
      if (!root || !node || !root.contains(node)) {
        if (activeRef.current?.byCaret) clearPlaceholder();
        return;
      }
      const element = node instanceof Element ? node : node.parentElement;
      const mark = element?.closest<HTMLElement>('[data-md~="placeholder"]');
      if (mark && root.contains(mark)) showPlaceholder(mark, true);
      else if (activeRef.current?.byCaret) clearPlaceholder();
    };
    document.addEventListener("selectionchange", onSelection);
    return () => document.removeEventListener("selectionchange", onSelection);
  });
  // Values that arrive while a preview is open update it.
  useEffect(() => {
    const active = activeRef.current;
    if (active?.anchor.isConnected) showTip(active.anchor, active.marks);
  }, [placeholderValues]);
  // An edit can rebuild the marks; the preview starts again on the next move.
  useEffect(() => {
    clearPlaceholder();
  }, [message]);

  return (
    <InputContainer
      className="opal-input-textarea"
      variant={variant}
      grows
      focusTarget={() => editor.ref.current}
      onFieldBlur={() => {
        setFocused(false);
        onBlur?.();
      }}
    >
      <div
        ref={wrapperRef}
        className="relative flex-1 min-w-0 overflow-y-auto overscroll-contain"
        onPointerOver={placeholders ? onPointerOver : undefined}
        onPointerLeave={placeholders ? onPointerLeave : undefined}
      >
        <RichPromptEditable
          editor={editor}
          menu={disabled ? undefined : menu}
          placeholderMenu={
            disabled || !placeholders ? undefined : placeholderMenu
          }
          disabled={disabled}
          placeholder={placeholder}
          ariaLabel={ariaLabel ?? placeholder}
          id={id}
          data-testid={testId}
          onFocus={() => setFocused(true)}
          onPaste={disabled ? undefined : handlePaste}
          className={cn(
            "opal-input-field opal-input-textarea-field h-fit",
            "whitespace-pre-wrap wrap-break-word"
          )}
        />
      </div>
      {rightSection && (
        <div className="opal-input-textarea-right">{rightSection}</div>
      )}
      {placeholderTip &&
        createPortal(
          // The look of an Opal `Tooltip`, which needs a React trigger; the
          // placeholder marks are the editor's DOM.
          // The outer box places the tooltip; the tooltip's own animation
          // sets its `transform`.
          <div
            className="fixed z-tooltip -translate-x-1/2 -translate-y-full pointer-events-none"
            style={{ left: placeholderTip.left, top: placeholderTip.top }}
          >
            <div
              id={tipId}
              role="tooltip"
              className="opal-tooltip dark"
              data-side="top"
            >
              <Text font="secondary-body" color="inherit" as="p">
                {placeholderTip.text}
              </Text>
            </div>
          </div>,
          document.body
        )}
    </InputContainer>
  );
}
