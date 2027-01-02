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
import type { ComposedMention, PlacedMention } from "@/lib/chat/types";
import { useIntegrationsById } from "@/lib/integrations/hooks";
import { useMentionMenu, usePlaceholderMenu } from "@/lib/chat/hooks";
import { readMentions, setSkillTileWarning } from "@/lib/richInputTile";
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

const PLACEHOLDER = '[data-md~="placeholder"]';

/** The placeholder under the pointer, or under the caret. */
interface ActivePlaceholder {
  /** Its marks, from `{{` to `}}`. */
  marks: HTMLElement[];
  byCaret: boolean;
  /** Where its tooltip points. */
  left: number;
  top: number;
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
  const describe = useTranslations("chat.input.placeholders");
  const placeholderMenu = usePlaceholderMenu(
    useMemo(
      () =>
        placeholders
          ? placeholderEntries(placeholders, placeholderValues, describe)
          : [],
      [placeholders, placeholderValues, describe]
    ),
    editor.replaceToken
  );
  const [focused, setFocused] = useState(false);
  const t = useTranslations("chat.input.richTile.mentionTile");
  const tMark = useTranslations("chat.input.richTile.placeholderMark");

  const { message, setMessage, ref } = editor;
  // The `value` that the editor holds, and its content when the field last
  // set or reported it: only a later change is an edit of the user. The
  // content comes from the DOM, since the editor's state follows a render
  // later.
  const heldRef = useRef<{ value: string | null; content: string }>({
    value: null,
    content: "",
  });
  const readEditor = () => {
    const { text, mentions: tiles } = ref.current
      ? readMentions(ref.current)
      : { text: "", mentions: [] };
    return { text, tiles, key: `${tiles.map(mentionKey).join()}|${text}` };
  };
  const setContent = (
    text: string,
    tiles: readonly ComposedMention[],
    undoable: boolean
  ) => {
    setMessage(text, tiles, { focus: false, undoable });
    heldRef.current = { value: text, content: readEditor().key };
  };

  // A new `value` from outside the field sets the content. Undo must not empty
  // a field that the form filled in, so the first text is no undo step.
  useEffect(() => {
    if (value === heldRef.current.value) return;
    setContent(
      value,
      mentions
        ? wordMentions(value, mentions)
        : textMentions(value, menu.entries),
      Boolean(heldRef.current.value)
    );
  }, [value, setMessage]);

  // Skills can arrive after the text. While the user is not editing, a
  // text-only field shows the tiles of the names it now knows, and keeps the
  // tiles whose skill is gone, so they can warn.
  useEffect(() => {
    if (mentions || focused) return;
    const { text, tiles } = readEditor();
    const known = wordMentions(text, [
      ...textMentions(text, menu.entries),
      ...tiles,
    ]);
    if (known.length !== tiles.length) setContent(text, known, false);
  }, [menu.entries, focused]);

  useEffect(() => {
    const { text, tiles, key } = readEditor();
    if (key === heldRef.current.content) return;
    heldRef.current = { value: text, content: key };
    onChange(text, tiles);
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
    if (!menu.skillsLoaded) return;
    const skills = new Map(menu.entries.skills.map((s) => [s.name, s]));
    ref.current
      ?.querySelectorAll<HTMLElement>('[data-mention-type="skill"]')
      .forEach((tile) => {
        const skill = skills.get(tile.getAttribute("data-mention-name") ?? "");
        const partial = shared && skill?.forEveryone === false;
        setSkillTileWarning(
          tile,
          !skill ? t("missingSkill") : partial ? t("skillNotForEveryone") : null
        );
      });
  }, [message, editor.mentions, menu.entries, menu.skillsLoaded, shared, t]);

  // The active placeholder has a hover background, and a tooltip says what it
  // becomes in the user's chat now.
  const tipId = useId();
  const [active, setActive] = useState<ActivePlaceholder | null>(null);
  const activate = (target: Element | null | undefined, byCaret: boolean) => {
    const mark = target?.closest<HTMLElement>(PLACEHOLDER);
    if (!mark) {
      setActive((was) => (was?.byCaret === byCaret ? null : was));
      return;
    }
    const all = Array.from(
      ref.current?.querySelectorAll<HTMLElement>(PLACEHOLDER) ?? []
    );
    const at = all.indexOf(mark);
    const marks = all.slice(
      all.findLastIndex((m, i) => i <= at && m.matches('[data-md~="open"]')),
      all.findIndex((m, i) => i >= at && m.matches('[data-md~="close"]')) + 1
    );
    // At the part under the pointer: a token can wrap onto two lines.
    const { left, width, top } = mark.getBoundingClientRect();
    setActive((was) =>
      was?.marks.includes(mark)
        ? was
        : { marks, byCaret, left: left + width / 2, top }
    );
  };
  useEffect(() => {
    for (const mark of active?.marks ?? []) {
      mark.setAttribute("data-placeholder-hover", "");
      mark.setAttribute("aria-describedby", tipId);
    }
    return () => {
      for (const mark of active?.marks ?? []) {
        mark.removeAttribute("data-placeholder-hover");
        mark.removeAttribute("aria-describedby");
      }
    };
  }, [active, tipId]);
  // The keyboard path: a caret in a placeholder shows its preview.
  useEffect(() => {
    if (!placeholders) return;
    const onSelection = () => {
      const caret = window.getSelection();
      const node = caret?.isCollapsed ? caret.anchorNode : null;
      const inside = ref.current?.contains(node) ? node : null;
      activate(
        inside instanceof Element ? inside : inside?.parentElement,
        true
      );
    };
    document.addEventListener("selectionchange", onSelection);
    return () => document.removeEventListener("selectionchange", onSelection);
  }, [placeholders]);
  // An edit can rebuild the marks; the preview starts again on the next move.
  useEffect(() => setActive(null), [message]);

  const preview =
    placeholders &&
    active &&
    previewPlaceholder(
      placeholders,
      active.marks.map((mark) => mark.textContent).join(""),
      placeholderValues
    );
  const tip =
    preview &&
    preview.kind !== "loading" &&
    (preview.kind === "value"
      ? preview.value
      : tMark(`${preview.kind}Tooltip`));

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
        onPointerOver={(event) =>
          activate(event.target instanceof Element ? event.target : null, false)
        }
        onPointerLeave={() => activate(null, false)}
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
      {tip &&
        createPortal(
          // The look of an Opal `Tooltip`, which needs a React trigger; the
          // placeholder marks are the editor's DOM.
          // The outer box places it, as its animation sets `transform`.
          <div
            className="fixed z-tooltip -translate-x-1/2 -translate-y-full pointer-events-none"
            style={{ left: active.left, top: active.top - TOOLTIP_OFFSET_PX }}
          >
            <div
              id={tipId}
              role="tooltip"
              className="opal-tooltip dark"
              data-side="top"
            >
              <Text font="secondary-body" color="inherit" as="p">
                {tip}
              </Text>
            </div>
          </div>,
          document.body
        )}
    </InputContainer>
  );
}
