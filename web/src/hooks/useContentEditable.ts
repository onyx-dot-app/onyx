import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import {
  setCursorToEnd as setCursorToEndUtil,
  setCursorAfterNode,
  setCursorBeforeNode,
  insertTextAtCursor as insertTextAtCursorUtil,
  insertNodeAtCursor as insertNodeAtCursorUtil,
  readContent,
  getTextContent,
  selectedTileText,
  selectionIsNode,
  deleteTokenAtCursor,
  stripLeadingBr,
  captureSnapshot,
  caretOnEdgeLine,
  restoreSnapshot,
  snapshotsEqual,
  pushBoundedSnapshot,
  scrollCaretIntoView,
  type CaretText,
  type EditableSnapshot,
} from "@/lib/contentEditable";
import {
  createRichInputTileNode,
  tileMention,
  deleteCharBetweenTiles,
  getAdjacentRichTile,
  moveFocusPastTiles,
  shouldCreatePasteTile,
  getPasteTileText,
  isMentionTile,
  MENTION_TILE_TYPE,
  PASTE_TILE_SELECTOR,
  PASTE_TILE_TYPE,
  pasteTiles as readPasteTiles,
  setRichTileText,
  type PasteTile,
  type RichTileText,
} from "@/lib/richInputTile";
import {
  breakListLine,
  decorateMarks,
  deleteTaskBoxAtCaret,
  indentListLine,
  leaveTaskBoxes,
  linkTarget,
  readTaskBoxes,
  sameTaskBoxes,
  selectedTaskBoxes,
  toggleMark,
  toggleTaskBox,
  type PlaceholderCheck,
  type TaskBox,
} from "@/lib/richInputMarks";
import {
  MENTION_TRIGGER,
  mentionKey,
  placeMentions,
} from "@/lib/chat/mentions";
import type { ComposedMention, Mention, PlacedMention } from "@/lib/chat/types";

type PasteTileData = { text: string; tile: HTMLElement };

// App-level undo history: the native undo stack can't see programmatic
// mutations (paste, tiles, drafts), so it must never run against the input.
const UNDO_COALESCE_MS = 1000;

/** The markdown delimiter that each Ctrl/Cmd key puts around the selection. */
const MARK_KEYS: Record<string, { delimiter: string; shift: boolean }> = {
  b: { delimiter: "**", shift: false },
  i: { delimiter: "*", shift: false },
  u: { delimiter: "__", shift: false },
  x: { delimiter: "~~", shift: true },
};

const CARET_KEYS = new Set([
  "ArrowLeft",
  "ArrowRight",
  "ArrowUp",
  "ArrowDown",
  "Home",
  "End",
  "PageUp",
  "PageDown",
]);

export interface UseContentEditableOptions {
  initialContent?: string;
  wrapperRef: React.RefObject<HTMLDivElement | null>;
  minHeight?: number;
  maxHeight?: number;
  pasteTilesEnabled?: boolean;
  onContentChange?: (text: string) => void;
  disabled?: boolean;
  /** Focus the input on mount. A form field leaves the focus where it is. */
  autoFocus?: boolean;
  /** Marks each `{{name}}` token, and the ones this check does not know.
   * Without it, `{{name}}` is plain text. */
  placeholders?: PlaceholderCheck;
}

export interface UseContentEditableReturn {
  ref: React.RefObject<HTMLDivElement | null>;
  message: string;
  /** One mention per mention tile in the input, in text order, at the
   * offset of its `/name` in `message`. */
  mentions: PlacedMention[];
  /** Replaces the content and puts a mention tile where
   * `lib/chat/mentions.ts:placeMentions` places each of `mentions`. */
  setMessage: (
    text: string,
    mentions?: readonly ComposedMention[],
    options?: { focus?: boolean }
  ) => void;
  clearMessage: () => void;
  /** Delete `token` around the caret: `token.before` ends at the caret. */
  deleteToken: (token: CaretText) => boolean;
  handleInput: (event: React.SyntheticEvent<HTMLDivElement>) => string;
  handleCompositionStart: () => void;
  handleCompositionEnd: () => void;
  insertTextAtCursor: (text: string) => void;
  insertTileAtCursor: (text: string) => HTMLElement | null;
  expandTile: (tile: HTMLElement) => void;
  /** Insert a mention tile and a space, replacing `token` (the `/<query>`
   * word around the caret). */
  insertMentionTile: (mention: Mention, token: CaretText) => boolean;
  /** Add a mention tile and a space after all the text. */
  appendMentionTile: (mention: Mention) => void;
  /** Replace `token` (the word around the caret) with `text`, as one undo
   * step. */
  replaceToken: (token: CaretText, text: string) => boolean;
  pasteText: (text: string) => void;
  /** Whether to show the "paste again to expand" hint — true while a paste tile exists. */
  pasteExpandHintVisible: boolean;
  handleCopy: (event: React.ClipboardEvent<HTMLDivElement>) => void;
  handleCut: (event: React.ClipboardEvent<HTMLDivElement>) => void;
  setCursorToEnd: () => void;
  resize: () => void;
  handleTileMouseDown: (event: React.MouseEvent<HTMLDivElement>) => void;
  handleTileClick: (event: React.MouseEvent<HTMLDivElement>) => void;
  handleTileKeyDown: (event: React.KeyboardEvent<HTMLDivElement>) => boolean;
  /** The paste tiles in the input, in text order. */
  pasteTiles: PasteTile[];
  /** The task boxes in the input, in text order, with their places in the
   *  wrapper. */
  taskBoxes: TaskBox[];
  /** Checks or clears a task box of the input. */
  toggleTask: (box: TaskBox) => void;
  /** The paste tile that the keyboard or a click on it opened. */
  tilePopover: PasteTileData | null;
  dismissTilePopover: () => void;
  removeTile: (tile: HTMLElement) => void;
  updateTileText: (tile: HTMLElement, newText: string) => void;
}

export function useContentEditable({
  initialContent = "",
  wrapperRef,
  minHeight = 44,
  maxHeight = 200,
  pasteTilesEnabled = false,
  onContentChange,
  disabled = false,
  autoFocus = true,
  placeholders,
}: UseContentEditableOptions): UseContentEditableReturn {
  const t = useTranslations("chat.input.richTile");
  const ref = useRef<HTMLDivElement>(null);
  const [message, setMessageState] = useState(initialContent);
  const messageRef = useRef(initialContent);
  // Owned by the DOM like `message`; mirrored so drafts and sends react to it.
  const [mentions, setMentionsState] = useState<PlacedMention[]>([]);
  const isComposingRef = useRef(false);
  const onContentChangeRef = useRef(onContentChange);
  const placeholdersRef = useRef(placeholders);
  const rafRef = useRef<number | null>(null);
  const wrapperPaddingYRef = useRef(0);
  const selectedTileRef = useRef<HTMLElement | null>(null);
  const plainPasteRef = useRef(false);
  const undoStackRef = useRef<EditableSnapshot[]>([]);
  const redoStackRef = useRef<EditableSnapshot[]>([]);
  const lastEditKindRef = useRef<string | null>(null);
  const lastEditAtRef = useRef(0);
  const [tilePopover, setTilePopover] = useState<PasteTileData | null>(null);
  // Owned by the DOM like `message`; mirrored so React can render each tile.
  const [pasteTiles, setPasteTilesState] = useState<PasteTile[]>([]);
  const setPasteTiles = useCallback((next: PasteTile[]) => {
    setPasteTilesState((current) =>
      current.length === next.length &&
      current.every(
        (tile, index) =>
          tile.element === next[index]?.element &&
          tile.text === next[index]?.text
      )
        ? current
        : next
    );
  }, []);
  // Owned by the DOM also. React draws a check box over each one.
  const [taskBoxes, setTaskBoxes] = useState<TaskBox[]>([]);
  const measureTaskBoxes = useCallback(() => {
    const el = ref.current;
    const wrapper = wrapperRef.current;
    let next = el && wrapper ? readTaskBoxes(el, wrapper) : [];
    if (el && next.length) {
      const selected = selectedTaskBoxes(el);
      next = next.map((box) => ({
        ...box,
        selected: selected.has(box.element),
      }));
    }
    setTaskBoxes((current) => (sameTaskBoxes(current, next) ? current : next));
  }, [wrapperRef]);
  // After the commit of a new message. The message sets the direction of
  // the input, which moves the boxes. `setMessage` and `clearMessage` change
  // the text with no input event.
  useLayoutEffect(() => {
    measureTaskBoxes();
  }, [message, measureTaskBoxes]);
  const [pasteExpandHintVisible, setPasteExpandHintVisible] = useState(false);

  // A new check marks the text again.
  useEffect(() => {
    placeholdersRef.current = placeholders;
    if (ref.current) decorateMarks(ref.current, placeholders);
  }, [placeholders]);

  useEffect(() => {
    onContentChangeRef.current = onContentChange;
  }, [onContentChange]);

  useEffect(() => {
    if (wrapperRef.current) {
      const cs = getComputedStyle(wrapperRef.current);
      wrapperPaddingYRef.current =
        parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
    }
  }, [wrapperRef]);

  useEffect(() => {
    if (disabled || !autoFocus) return;
    ref.current?.focus();
  }, []);

  useEffect(() => {
    if (!pasteTilesEnabled) return;

    function handleSelectionChange() {
      const el = ref.current;
      if (!el || !el.contains(document.activeElement ?? null)) return;

      const sel = window.getSelection();
      // A tile is selected only while the selection is that tile and no
      // more. A key or a click that moves the selection ends it, so Delete
      // and typing act where the selection is.
      const selected = selectedTileRef.current;
      if (selected && !selectionIsNode(sel, selected)) {
        selected.classList.remove("rich-input-tile-selected");
        selectedTileRef.current = null;
      }
      const tiles = el.querySelectorAll("[data-rich-tile]");
      tiles.forEach((tile) => {
        if (
          sel &&
          sel.rangeCount > 0 &&
          !sel.isCollapsed &&
          sel.getRangeAt(0).intersectsNode(tile)
        ) {
          tile.classList.add("rich-input-tile-in-selection");
        } else {
          tile.classList.remove("rich-input-tile-in-selection");
        }
      });
    }

    document.addEventListener("selectionchange", handleSelectionChange);
    return () =>
      document.removeEventListener("selectionchange", handleSelectionChange);
  }, [pasteTilesEnabled]);

  const clearTileSelection = useCallback(() => {
    if (selectedTileRef.current) {
      selectedTileRef.current.classList.remove("rich-input-tile-selected");
      selectedTileRef.current = null;
    }
  }, []);

  const resize = useCallback(() => {
    const wrapper = wrapperRef.current;
    const div = ref.current;
    if (!wrapper || !div) return;

    wrapper.style.height = `${minHeight}px`;
    const clamped = Math.min(
      Math.max(div.scrollHeight + wrapperPaddingYRef.current, minHeight),
      maxHeight
    );
    wrapper.style.height = `${clamped}px`;
  }, [wrapperRef, minHeight, maxHeight]);

  // A paste tile gets its content after the input measured itself, and the
  // content can go to a new row. So the input also follows the size of its
  // content. The next frame does the work: a size change inside the
  // observer's own call is an observer loop error. A new size can also move
  // a task box.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        resize();
        measureTaskBoxes();
      });
    });
    observer.observe(el);
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [resize, measureTaskBoxes]);

  const setMentions = useCallback((next: PlacedMention[]) => {
    setMentionsState((current) =>
      current.length === next.length &&
      current.every(
        (mention, index) =>
          next[index] !== undefined &&
          mentionKey(mention) === mentionKey(next[index]) &&
          mention.name === next[index].name &&
          mention.index === next[index].index
      )
        ? current
        : next
    );
  }, []);

  const createMentionTile = useCallback(
    (mention: Mention): HTMLSpanElement => {
      // The message keeps the `/`; the tile shows the bare name, as its icon
      // already marks it as a mention.
      return createRichInputTileNode({
        type: MENTION_TILE_TYPE,
        text: `${MENTION_TRIGGER}${mention.name}`,
        preview: mention.name,
        meta: "",
        mention,
        label: mention.name,
        removeLabel: t("mentionTile.removeButton.ariaLabel", {
          name: mention.name,
        }),
      });
    },
    [t]
  );

  const syncFromDOM = useCallback((): string => {
    const el = ref.current;
    if (!el) return "";

    // A paste tile has no text until React renders it, so look for tiles too.
    if (
      !isComposingRef.current &&
      !el.textContent &&
      el.innerHTML &&
      !el.querySelector("[data-rich-tile]")
    ) {
      el.innerHTML = "";
    }
    if (!isComposingRef.current) decorateMarks(el, placeholdersRef.current);

    const { text, tiles } = readContent(el);
    messageRef.current = text;
    setMessageState(text);
    setMentions(
      tiles.flatMap(({ tile, index }): PlacedMention[] => {
        const mention = tileMention(tile);
        return mention ? [{ ...mention, index }] : [];
      })
    );
    const tilesNow = readPasteTiles(el);
    setPasteTiles(tilesNow);
    setPasteExpandHintVisible(tilesNow.length > 0);
    measureTaskBoxes();
    onContentChangeRef.current?.(text);
    return text;
  }, [setMentions, setPasteTiles, measureTaskBoxes]);

  /** Push the current state as an undo restore point (starts a new undo unit). */
  const pushUndoSnapshot = useCallback((previous?: EditableSnapshot) => {
    const el = ref.current;
    if (!el) return;
    redoStackRef.current = [];
    lastEditKindRef.current = null;
    const stack = undoStackRef.current;
    const snapshot = previous ?? captureSnapshot(el);
    const top = stack[stack.length - 1];
    if (top && snapshotsEqual(top, snapshot)) return;
    pushBoundedSnapshot(stack, snapshot);
  }, []);

  /** Record an edit, coalescing bursts of the same kind into one undo unit. */
  const noteEdit = useCallback(
    (kind: string) => {
      const coalescible =
        kind === "typing" || kind === "deleting" || kind === "tile-edit";
      // Replacing a selection (e.g. Cmd+A then typing) is never a
      // continuation of a burst — its restore point must be pushed.
      const el = ref.current;
      const sel = window.getSelection();
      const replacesSelection =
        !!el &&
        !!sel &&
        sel.rangeCount > 0 &&
        !sel.isCollapsed &&
        el.contains(sel.getRangeAt(0).commonAncestorContainer);
      const now = Date.now();
      if (
        !coalescible ||
        replacesSelection ||
        lastEditKindRef.current !== kind ||
        now - lastEditAtRef.current > UNDO_COALESCE_MS
      ) {
        pushUndoSnapshot();
      }
      lastEditKindRef.current = coalescible ? kind : null;
      lastEditAtRef.current = now;
    },
    [pushUndoSnapshot]
  );

  const clearUndoHistory = useCallback(() => {
    undoStackRef.current = [];
    redoStackRef.current = [];
    lastEditKindRef.current = null;
  }, []);

  const performUndo = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const current = captureSnapshot(el);
    const stack = undoStackRef.current;
    let snapshot = stack.pop();
    // Skip no-op restore points (e.g. an op that bailed without mutating).
    while (snapshot && snapshotsEqual(snapshot, current))
      snapshot = stack.pop();
    if (!snapshot) return;
    pushBoundedSnapshot(redoStackRef.current, current);
    restoreSnapshot(el, snapshot);
    lastEditKindRef.current = null;
    clearTileSelection();
    setTilePopover(null);
    syncFromDOM();
    resize();
  }, [clearTileSelection, syncFromDOM, resize]);

  const performRedo = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const snapshot = redoStackRef.current.pop();
    if (!snapshot) return;
    pushBoundedSnapshot(undoStackRef.current, captureSnapshot(el));
    restoreSnapshot(el, snapshot);
    lastEditKindRef.current = null;
    clearTileSelection();
    setTilePopover(null);
    syncFromDOM();
    resize();
  }, [clearTileSelection, syncFromDOM, resize]);

  // A browser scrolls the caret into view, but not the padding under the
  // last line. Without this, the fade for "more text below" covers the line
  // that the user types.
  const revealLastLine = useCallback(() => {
    const el = ref.current;
    const wrapper = wrapperRef.current;
    if (!el || !wrapper || wrapper.scrollHeight <= wrapper.clientHeight) return;
    if (caretOnEdgeLine(el, "bottom")) wrapper.scrollTop = wrapper.scrollHeight;
  }, [wrapperRef]);

  // A caret that moves to the last line without an edit (an arrow key,
  // Ctrl/Cmd+End, a click) must clear the bottom fade too.
  useEffect(() => {
    function handleCaretMove() {
      if (document.activeElement === ref.current) revealLastLine();
    }
    document.addEventListener("selectionchange", handleCaretMove);
    return () =>
      document.removeEventListener("selectionchange", handleCaretMove);
  }, [revealLastLine]);

  const toggleInlineMark = useCallback(
    (delimiter: string) => {
      const el = ref.current;
      if (!el) return;
      const snapshot = captureSnapshot(el);
      if (!toggleMark(el, delimiter)) return;
      pushUndoSnapshot(snapshot);
      syncFromDOM();
      resize();
    },
    [pushUndoSnapshot, syncFromDOM, resize]
  );

  const toggleTask = useCallback(
    (box: TaskBox) => {
      const el = ref.current;
      if (!el?.isContentEditable || !el.contains(box.element)) return;
      pushUndoSnapshot();
      toggleTaskBox(box.element);
      syncFromDOM();
    },
    [pushUndoSnapshot, syncFromDOM]
  );

  // The caret steps over a task box and its space as one unit, and a box in
  // the selected text shows as selected.
  useEffect(() => {
    let focus: number | null = null;
    function keepCaretOutOfTaskBoxes() {
      const el = ref.current;
      if (!el || isComposingRef.current) return;
      focus = leaveTaskBoxes(el, focus);
      measureTaskBoxes();
    }
    document.addEventListener("selectionchange", keepCaretOutOfTaskBoxes);
    return () =>
      document.removeEventListener("selectionchange", keepCaretOutOfTaskBoxes);
  }, [measureTaskBoxes]);

  const indentList = useCallback(
    (outdent: boolean): boolean => {
      const el = ref.current;
      if (!el) return false;
      const snapshot = captureSnapshot(el);
      const result = indentListLine(el, outdent);
      if (result === "moved") {
        pushUndoSnapshot(snapshot);
        syncFromDOM();
        resize();
      }
      // In a list item, Tab never moves focus out of the input.
      return result !== null;
    },
    [pushUndoSnapshot, syncFromDOM, resize]
  );

  const handleInput = useCallback(
    (_event: React.SyntheticEvent<HTMLDivElement>): string => {
      if (isComposingRef.current) return messageRef.current;
      clearTileSelection();
      const el = ref.current;
      if (el && stripLeadingBr(el)) {
        // The stray <br> sat before the caret-at-start; collapse to the start.
        const s = window.getSelection();
        if (s) {
          const r = document.createRange();
          r.setStart(el, 0);
          r.collapse(true);
          s.removeAllRanges();
          s.addRange(r);
        }
      }
      const text = syncFromDOM();
      resize();
      revealLastLine();
      return text;
    },
    [syncFromDOM, resize, clearTileSelection, revealLastLine]
  );

  const handleCompositionStart = useCallback(() => {
    pushUndoSnapshot();
    isComposingRef.current = true;
    if (ref.current) {
      ref.current.removeAttribute("data-empty");
    }
  }, [pushUndoSnapshot]);

  const handleCompositionEnd = useCallback(() => {
    isComposingRef.current = false;
    plainPasteRef.current = false;
    lastEditKindRef.current = null;
    syncFromDOM();
    resize();
  }, [syncFromDOM, resize]);

  const disabledRef = useRef(disabled);
  useEffect(() => {
    disabledRef.current = disabled;
  }, [disabled]);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    function handleBeforeInput(event: Event) {
      if (disabledRef.current) return;
      const inputType = (event as InputEvent).inputType;
      if (inputType === "historyUndo") {
        event.preventDefault();
        performUndo();
        return;
      }
      if (inputType === "historyRedo") {
        event.preventDefault();
        performRedo();
        return;
      }
      if (isComposingRef.current || inputType === "insertCompositionText") {
        return;
      }
      if (
        inputType === "insertText" ||
        inputType === "insertParagraph" ||
        inputType === "insertLineBreak"
      ) {
        noteEdit("typing");
      } else if (
        inputType === "deleteContentBackward" ||
        inputType === "deleteContentForward"
      ) {
        noteEdit("deleting");
        if (deleteCharBetweenTiles(inputType === "deleteContentBackward")) {
          event.preventDefault();
          syncFromDOM();
          resize();
          return;
        }
        // A task box and its space go as one unit.
        if (
          ref.current &&
          deleteTaskBoxAtCaret(
            ref.current,
            inputType === "deleteContentForward"
          )
        ) {
          event.preventDefault();
          syncFromDOM();
          resize();
          return;
        }
      } else {
        noteEdit(inputType);
      }
      if (
        (inputType === "insertLineBreak" || inputType === "insertParagraph") &&
        ref.current &&
        breakListLine(ref.current)
      ) {
        event.preventDefault();
        syncFromDOM();
        resize();
        if (wrapperRef.current) scrollCaretIntoView(wrapperRef.current);
        revealLastLine();
        return;
      }
      // An Enter that the host does not take, as in a form field: the
      // browser's paragraph is a `<div>`, which the `/` menu and the text
      // read as no line, so it gets a newline instead.
      if (inputType === "insertParagraph" && ref.current) {
        event.preventDefault();
        insertTextAtCursorUtil(ref.current, "\n");
        syncFromDOM();
        resize();
        if (wrapperRef.current) scrollCaretIntoView(wrapperRef.current);
        revealLastLine();
      }
    }

    function handleUndoKeys(event: KeyboardEvent) {
      if (disabledRef.current) return;
      const mod = event.metaKey || event.ctrlKey;
      if (mod && !event.altKey && event.key.toLowerCase() === "z") {
        // Intercept even with empty stacks so native undo never runs.
        event.preventDefault();
        if (event.shiftKey) {
          performRedo();
        } else {
          performUndo();
        }
        return;
      }
      if (
        mod &&
        !event.altKey &&
        !event.shiftKey &&
        event.key.toLowerCase() === "y"
      ) {
        event.preventDefault();
        performRedo();
        return;
      }
      const mark = MARK_KEYS[event.key.toLowerCase()];
      if (mod && !event.altKey && mark && mark.shift === event.shiftKey) {
        // The native shortcut adds `<b>`, `<i>` or `<u>`, which is not text.
        event.preventDefault();
        toggleInlineMark(mark.delimiter);
        return;
      }
      // Tab moves a list item one level in, and Shift+Tab one level out.
      // Outside a list, Tab moves focus as usual.
      if (
        event.key === "Tab" &&
        !mod &&
        !event.altKey &&
        !event.isComposing &&
        indentList(event.shiftKey)
      ) {
        event.preventDefault();
        return;
      }
      if (CARET_KEYS.has(event.key)) {
        lastEditKindRef.current = null;
      }
    }

    function handleCaretMouseDown() {
      lastEditKindRef.current = null;
    }

    // A click in the input places the caret, so a link opens only with
    // Ctrl or Cmd held.
    function handleLinkClick(event: MouseEvent) {
      if (!el || !(event.metaKey || event.ctrlKey)) return;
      const href = linkTarget(el, event.target as Node | null);
      if (!href) return;
      event.preventDefault();
      window.open(href, "_blank", "noopener,noreferrer");
    }

    // The CSS shows a link as one that a click opens while the key is down.
    function trackFollowKey(event: KeyboardEvent) {
      el?.toggleAttribute("data-follow-links", event.metaKey || event.ctrlKey);
    }
    function clearFollowKey() {
      el?.removeAttribute("data-follow-links");
    }

    el.addEventListener("beforeinput", handleBeforeInput);
    el.addEventListener("keydown", handleUndoKeys);
    el.addEventListener("mousedown", handleCaretMouseDown);
    el.addEventListener("click", handleLinkClick);
    window.addEventListener("keydown", trackFollowKey);
    window.addEventListener("keyup", trackFollowKey);
    window.addEventListener("blur", clearFollowKey);
    return () => {
      el.removeEventListener("beforeinput", handleBeforeInput);
      el.removeEventListener("keydown", handleUndoKeys);
      el.removeEventListener("mousedown", handleCaretMouseDown);
      el.removeEventListener("click", handleLinkClick);
      window.removeEventListener("keydown", trackFollowKey);
      window.removeEventListener("keyup", trackFollowKey);
      window.removeEventListener("blur", clearFollowKey);
      clearFollowKey();
    };
  }, [
    performUndo,
    performRedo,
    noteEdit,
    toggleInlineMark,
    indentList,
    syncFromDOM,
    resize,
    wrapperRef,
    revealLastLine,
  ]);

  const setMessage = useCallback(
    (
      text: string,
      picked: readonly ComposedMention[] = [],
      { focus = true } = {}
    ) => {
      const el = ref.current;
      if (!el) return;

      pushUndoSnapshot();
      clearTileSelection();
      setTilePopover(null);
      setPasteExpandHintVisible(false);

      el.textContent = "";
      let textStart = 0;
      // A tile writes `/name`, also over the `@name` of an old message.
      let message = "";
      const placed = placeMentions(text, picked);
      for (const mention of placed) {
        const before = text.slice(textStart, mention.index);
        el.append(before, createMentionTile(mention));
        message += `${before}${MENTION_TRIGGER}${mention.name}`;
        textStart =
          mention.index + MENTION_TRIGGER.length + mention.name.length;
      }
      el.append(text.slice(textStart));
      el.normalize();
      decorateMarks(el, placeholdersRef.current);
      message += text.slice(textStart);
      messageRef.current = message;
      setMessageState(message);
      setMentions(placed);
      setPasteTiles([]);
      resize();
      onContentChangeRef.current?.(message);

      if (rafRef.current !== null) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      if (disabledRef.current) return;
      if (!focus) {
        if (el.ownerDocument.activeElement === el) setCursorToEndUtil(el);
        return;
      }

      // No cancel on unmount: a dev double mount would drop the caret move.
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        if (ref.current) {
          ref.current.focus();
          setCursorToEndUtil(ref.current);
        }
      });
    },
    [
      resize,
      clearTileSelection,
      pushUndoSnapshot,
      setMentions,
      createMentionTile,
    ]
  );

  const clearMessage = useCallback(() => {
    if (!ref.current) return;

    clearUndoHistory();
    clearTileSelection();
    setTilePopover(null);
    setPasteExpandHintVisible(false);

    // An input that was empty keeps its size. The measure forces a layout,
    // which a chat switch would pay with the new chat's messages in the page.
    const wasEmpty = ref.current.innerHTML === "";
    ref.current.innerHTML = "";
    messageRef.current = "";
    setMessageState("");
    setMentions([]);
    setPasteTiles([]);
    if (!wasEmpty) resize();
    onContentChangeRef.current?.("");
  }, [resize, clearTileSelection, clearUndoHistory, setMentions]);

  const deleteToken = useCallback(
    (token: CaretText): boolean => {
      const el = ref.current;
      if (!el) return false;
      const snapshot = captureSnapshot(el);
      if (!deleteTokenAtCursor(el, token)) return false;
      pushUndoSnapshot(snapshot);
      syncFromDOM();
      resize();
      return true;
    },
    [pushUndoSnapshot, syncFromDOM, resize]
  );

  const insertTextAtCursor = useCallback(
    (text: string) => {
      if (!ref.current) return;
      pushUndoSnapshot();
      insertTextAtCursorUtil(ref.current, text);
      syncFromDOM();
      resize();
    },
    [syncFromDOM, resize, pushUndoSnapshot]
  );

  const pasteTileText = useCallback(
    (text: string): RichTileText =>
      getPasteTileText(text, (values) => t("pasteTile.ariaLabel", values)),
    [t]
  );

  const insertTileAtCursor = useCallback(
    (text: string): HTMLElement | null => {
      if (!ref.current) return null;
      pushUndoSnapshot();
      const tile = createRichInputTileNode({
        type: PASTE_TILE_TYPE,
        ...pasteTileText(text),
        removeLabel: t("pasteTile.removeButton.ariaLabel"),
      });
      insertNodeAtCursorUtil(ref.current, tile);
      setCursorAfterNode(tile);

      syncFromDOM();
      resize();
      return tile;
    },
    [syncFromDOM, resize, pushUndoSnapshot, pasteTileText, t]
  );

  const expandTile = useCallback(
    (tile: HTMLElement) => {
      const el = ref.current;
      if (!el || !el.contains(tile)) return;

      pushUndoSnapshot();
      const sel = window.getSelection();
      const caret =
        sel && sel.rangeCount > 0 ? sel.getRangeAt(0).cloneRange() : null;

      const textNode = document.createTextNode(
        tile.getAttribute("data-text") ?? ""
      );
      tile.replaceWith(textNode);

      if (selectedTileRef.current === tile) selectedTileRef.current = null;
      setTilePopover(null);

      el.focus();
      // Restore the caret if it's still in the input; a caret on the now-detached
      // tile (or in the popover) fails this and falls back to the text end.
      if (
        caret &&
        el.contains(caret.startContainer) &&
        el.contains(caret.endContainer)
      ) {
        sel!.removeAllRanges();
        sel!.addRange(caret);
      } else {
        setCursorAfterNode(textNode);
        el.normalize();
      }

      syncFromDOM();
      resize();
    },
    [syncFromDOM, resize, pushUndoSnapshot]
  );

  const insertMentionTile = useCallback(
    (mention: Mention, token: CaretText): boolean => {
      const el = ref.current;
      if (!el) return false;
      pushUndoSnapshot();
      // Bail if the typed `/<query>` can't be verifiably removed, since the
      // tile would then sit beside its own partial text.
      if (!deleteTokenAtCursor(el, token)) return false;
      insertNodeAtCursorUtil(el, createMentionTile(mention));
      insertTextAtCursorUtil(el, " ");
      syncFromDOM();
      resize();
      return true;
    },
    [syncFromDOM, resize, pushUndoSnapshot, createMentionTile]
  );

  const replaceToken = useCallback(
    (token: CaretText, text: string): boolean => {
      const el = ref.current;
      if (!el) return false;
      pushUndoSnapshot();
      if (!deleteTokenAtCursor(el, token)) return false;
      insertTextAtCursorUtil(el, text);
      syncFromDOM();
      resize();
      return true;
    },
    [syncFromDOM, resize, pushUndoSnapshot]
  );

  const appendMentionTile = useCallback(
    (mention: Mention) => {
      const el = ref.current;
      if (!el) return;
      pushUndoSnapshot();
      clearTileSelection();
      el.focus();
      setCursorToEndUtil(el);
      const text = getTextContent(el);
      if (text !== "" && !/\s$/.test(text)) insertTextAtCursorUtil(el, " ");
      insertNodeAtCursorUtil(el, createMentionTile(mention));
      insertTextAtCursorUtil(el, " ");
      syncFromDOM();
      resize();
    },
    [
      syncFromDOM,
      resize,
      pushUndoSnapshot,
      createMentionTile,
      clearTileSelection,
    ]
  );

  const findMatchingPasteTile = useCallback(
    (text: string): HTMLElement | null => {
      const el = ref.current;
      if (!el) return null;
      return (
        Array.from(el.querySelectorAll<HTMLElement>(PASTE_TILE_SELECTOR)).find(
          (tile) => tile.getAttribute("data-text") === text
        ) ?? null
      );
    },
    []
  );

  const pasteText = useCallback(
    (text: string) => {
      const plainPaste = plainPasteRef.current;
      plainPasteRef.current = false;
      // A paste replaces a selected tile, so the tile's selection and editor end.
      clearTileSelection();
      setTilePopover(null);

      if (pasteTilesEnabled && !plainPaste && shouldCreatePasteTile(text)) {
        // A paste over a selection replaces it, so it never expands a tile.
        const existing =
          window.getSelection()?.isCollapsed === false
            ? null
            : findMatchingPasteTile(text);
        if (existing) {
          expandTile(existing);
          return;
        }
        insertTileAtCursor(text);
      } else {
        insertTextAtCursor(text);
      }
    },
    [
      pasteTilesEnabled,
      clearTileSelection,
      insertTileAtCursor,
      insertTextAtCursor,
      expandTile,
      findMatchingPasteTile,
    ]
  );

  const removeTile = useCallback(
    (tile: HTMLElement) => {
      const el = ref.current;
      if (!el?.contains(tile)) return;
      pushUndoSnapshot();
      const next = tile.nextSibling;
      tile.remove();
      // The remove button is in a portal, so the input's own mouse-down
      // reset does not run: clear the selection of any tile here.
      clearTileSelection();
      setTilePopover(null);
      // The remove button of a paste tile takes focus, so give it back.
      el.focus();
      if (next && el.contains(next)) setCursorBeforeNode(next);
      else setCursorToEndUtil(el);
      syncFromDOM();
      resize();
    },
    [syncFromDOM, resize, pushUndoSnapshot, clearTileSelection]
  );

  const handleTileMouseDown = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      clearTileSelection();
      if (disabledRef.current) return;

      const target = event.target as HTMLElement;
      const removeBtn = target.closest("[data-rich-tile-remove]");
      if (!removeBtn) return;

      event.preventDefault();
      const tile = removeBtn.closest<HTMLElement>("[data-rich-tile]");
      if (tile) removeTile(tile);
    },
    [clearTileSelection, removeTile]
  );

  const handleTileClick = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      if (disabledRef.current) return;

      const target = event.target as HTMLElement;
      if (target.closest("[data-rich-tile-remove]")) return;

      const tile = target.closest<HTMLElement>("[data-rich-tile]");
      if (tile) {
        // Mention tiles don't use the paste-edit popover.
        if (isMentionTile(tile)) return;
        const text = tile.getAttribute("data-text") ?? "";
        setTilePopover({ text, tile });
      } else {
        setTilePopover(null);
        clearTileSelection();
      }
    },
    [clearTileSelection]
  );

  const dismissTilePopover = useCallback(() => {
    setTilePopover(null);
    syncFromDOM();
    ref.current?.focus();
    if (
      selectedTileRef.current &&
      ref.current?.contains(selectedTileRef.current)
    ) {
      const s = window.getSelection();
      if (s) {
        const r = document.createRange();
        r.selectNode(selectedTileRef.current);
        s.removeAllRanges();
        s.addRange(r);
      }
    }
  }, [syncFromDOM]);

  const updateTileText = useCallback(
    (tile: HTMLElement, newText: string) => {
      if (!ref.current?.contains(tile)) return;

      if (!newText.trim()) {
        pushUndoSnapshot();
        const next = tile.nextSibling;
        const prev = tile.previousSibling;
        tile.remove();
        selectedTileRef.current = null;
        // Before the sync: it can replace `next` and `prev` when it marks
        // the text, and it keeps the caret.
        ref.current?.focus();
        if (next) {
          setCursorBeforeNode(next);
        } else if (prev) {
          setCursorAfterNode(prev);
        } else {
          setCursorToEndUtil(ref.current!);
        }
        syncFromDOM();
        resize();
        setTilePopover(null);
        ref.current?.normalize();
        return;
      }

      noteEdit("tile-edit");
      setRichTileText(tile, pasteTileText(newText));
      syncFromDOM();
    },
    [syncFromDOM, resize, pushUndoSnapshot, noteEdit, pasteTileText]
  );

  const handleTileKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLDivElement>): boolean => {
      const isModifier =
        event.key === "Control" ||
        event.key === "Meta" ||
        event.key === "Shift" ||
        event.key === "Alt";
      const isPasteShortcut =
        (event.ctrlKey || event.metaKey) &&
        (event.key === "v" || event.key === "V");
      // Arm plain paste on Ctrl/Cmd+Shift+V; any other key disarms a stale flag.
      if (isPasteShortcut) {
        plainPasteRef.current = event.shiftKey;
      } else if (!isModifier) {
        plainPasteRef.current = false;
      }

      // A modifier by itself changes nothing. A selected tile stays in the
      // selection, so Shift with a movement key extends from the tile.
      if (isModifier) return false;

      const isNav = event.key === "ArrowLeft" || event.key === "ArrowRight";
      const isDelete = event.key === "Backspace" || event.key === "Delete";

      // Enter on selected tile → open popover (paste tiles only; mention tiles
      // have no editable text, so Enter is a no-op that keeps them selected).
      if (event.key === "Enter" && selectedTileRef.current) {
        event.preventDefault();
        const tile = selectedTileRef.current;
        if (isMentionTile(tile)) return true;
        const text = tile.getAttribute("data-text") ?? "";
        setTilePopover({ text, tile });
        return true;
      }

      // The browser moves to the line end after this, from a place where it
      // can.
      const rtl =
        !!ref.current && getComputedStyle(ref.current).direction === "rtl";
      const towardLineEnd =
        !event.altKey &&
        (event.key === "End" ||
          (event.metaKey && event.key === (rtl ? "ArrowLeft" : "ArrowRight")) ||
          (event.ctrlKey && !event.metaKey && event.key === "e"));
      if (towardLineEnd) {
        clearTileSelection();
        moveFocusPastTiles(event.shiftKey);
        setTilePopover(null);
        return false;
      }

      // Modifier combos (Ctrl+C, Ctrl+X, etc.) pass through without deselecting
      if (event.ctrlKey || event.metaKey) {
        return false;
      }

      // Unrelated keys deselect tile and place cursor after it
      if (!isNav && !isDelete) {
        if (selectedTileRef.current) {
          const tile = selectedTileRef.current;
          clearTileSelection();
          setCursorAfterNode(tile);
        }
        setTilePopover(null);
        return false;
      }

      setTilePopover(null);

      if (selectedTileRef.current) {
        const selected = selectedTileRef.current;

        if (isNav) {
          // Deselect; let the native arrow collapse the selection to the right
          // edge (it renders the caret correctly, unlike a manual tile-boundary
          // range, which had no caret rect and needed a second press).
          clearTileSelection();
          return false;
        }

        if (isDelete) {
          event.preventDefault();
          pushUndoSnapshot();
          selected.remove();
          selectedTileRef.current = null;
          syncFromDOM();
          resize();
          return true;
        }

        clearTileSelection();
        return false;
      }

      const sel = window.getSelection();
      if (!sel || sel.rangeCount === 0 || !sel.isCollapsed) {
        return false;
      }

      const range = sel.getRangeAt(0);

      // Chrome deletes a leading contentEditable=false tile when Backspace is
      // pressed with nothing before the caret. That deletion is a no-op anyway
      // (nothing to the left), so block it — otherwise it eats the tile or
      // leaves an empty first line above it.
      const el = ref.current;
      if (
        event.key === "Backspace" &&
        el &&
        el.contains(range.startContainer)
      ) {
        const before = document.createRange();
        before.selectNodeContents(el);
        before.setEnd(range.startContainer, range.startOffset);
        if (before.collapsed) {
          event.preventDefault();
          return true;
        }
      }

      let direction: "before" | "after";
      if (isDelete) {
        direction = event.key === "Backspace" ? "before" : "after";
      } else {
        // Arrow keys are physical, so in RTL the left arrow moves toward
        // the DOM-following tile.
        const rtl = el ? getComputedStyle(el).direction === "rtl" : false;
        const towardStart = (event.key === "ArrowLeft") !== rtl;
        direction = towardStart ? "before" : "after";
      }

      let tile = getAdjacentRichTile(range, direction);

      if (!tile) return false;

      // First press: highlight the tile and select it to hide the caret
      event.preventDefault();
      tile.classList.add("rich-input-tile-selected");
      selectedTileRef.current = tile;
      const s = window.getSelection();
      if (s) {
        const r = document.createRange();
        r.selectNode(tile);
        s.removeAllRanges();
        s.addRange(r);
      }
      return true;
    },
    [syncFromDOM, resize, clearTileSelection, pushUndoSnapshot]
  );

  const handleCopy = useCallback(
    (event: React.ClipboardEvent<HTMLDivElement>) => {
      const text = ref.current ? selectedTileText(ref.current) : null;
      if (text === null) return;
      event.preventDefault();
      event.clipboardData.setData("text/plain", text);
    },
    []
  );

  const handleCut = useCallback(
    (event: React.ClipboardEvent<HTMLDivElement>) => {
      const text = ref.current ? selectedTileText(ref.current) : null;
      if (text === null) return;
      event.preventDefault();
      event.clipboardData.setData("text/plain", text);

      pushUndoSnapshot();
      window.getSelection()?.getRangeAt(0).deleteContents();
      selectedTileRef.current = null;
      syncFromDOM();
      resize();
    },
    [syncFromDOM, resize, pushUndoSnapshot]
  );

  const setCursorToEnd = useCallback(() => {
    if (!ref.current) return;
    setCursorToEndUtil(ref.current);
  }, []);

  return {
    ref,
    message,
    mentions,
    setMessage,
    clearMessage,
    deleteToken,
    handleInput,
    handleCompositionStart,
    handleCompositionEnd,
    insertTextAtCursor,
    insertTileAtCursor,
    expandTile,
    insertMentionTile,
    replaceToken,
    appendMentionTile,
    pasteText,
    pasteExpandHintVisible,
    handleCopy,
    handleCut,
    setCursorToEnd,
    resize,
    handleTileMouseDown,
    handleTileClick,
    handleTileKeyDown,
    pasteTiles,
    taskBoxes,
    toggleTask,
    tilePopover,
    dismissTilePopover,
    removeTile,
    updateTileText,
  };
}
