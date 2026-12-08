import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  autoUpdate,
  flip,
  offset,
  shift,
  size,
  useFloating,
  type ReferenceType,
} from "@floating-ui/react-dom";
import { contextualMenuWidthToCss } from "@opal/shared";
import useEventListener from "@opal/hooks/useEventListener";
import type {
  DropdownAlign,
  DropdownRow,
  DropdownSide,
  DropdownWidth,
  NavItem,
  RowGroup,
} from "@opal/components/dropdown/types";

// =============================================================================
// HOOK: useFoldedGroups
// =============================================================================

interface UseFoldedGroupsProps {
  isOpen: boolean;
  /** Post-filter groups in render order. */
  groups: RowGroup[];
  isSelected: (row: DropdownRow) => boolean;
  /** A search is on: groups open to show their matches, until folded. */
  searching: boolean;
  /** The view on show. A new view starts its groups afresh. */
  viewKey: string;
}

/**
 * Fold state for foldable groups, per open session. A group starts closed
 * unless it holds the selection, and starts open while a search is on;
 * either way a click on its title toggles it. The selection those defaults
 * read is the one from when the session started (the list opened, or a
 * search started or stopped); after that only a title click changes a
 * group, so a pick or a deselection while the list is open never folds
 * anything, and a group that arrives mid-session starts as it would have at
 * the start. Returns the groups with folded rows withheld, so rendering and
 * the keyboard order agree.
 */
export function useFoldedGroups({
  isOpen,
  groups,
  isSelected,
  searching,
  viewKey,
}: UseFoldedGroupsProps) {
  // The selection as the session found it. Held as state, not derived, so
  // the live selection cannot re-fold groups afterwards.
  const [sessionIsSelected, setSessionIsSelected] = useState(() => isSelected);
  // Keyed by the view it was made for: a new view's first render sees an
  // empty map.
  const [toggledState, setToggledState] = useState<{
    viewKey: string;
    map: ReadonlyMap<string, boolean>;
  }>({ viewKey, map: new Map() });
  const toggled: ReadonlyMap<string, boolean> =
    toggledState.viewKey === viewKey ? toggledState.map : new Map();
  const setToggled = useCallback(
    (map: ReadonlyMap<string, boolean>) => setToggledState({ viewKey, map }),
    [viewKey]
  );

  // Each open, search change, or new view starts a fresh session.
  const [session, setSession] = useState({ isOpen, searching, viewKey });
  if (
    session.isOpen !== isOpen ||
    session.searching !== searching ||
    session.viewKey !== viewKey
  ) {
    setSession({ isOpen, searching, viewKey });
    if (isOpen) {
      setSessionIsSelected(() => isSelected);
      setToggledState({ viewKey, map: new Map() });
    }
  }

  const isGroupOpen = useCallback(
    (group: RowGroup) => {
      if (!group.foldable || group.title === undefined) return true;
      const choice = toggled.get(group.key);
      if (choice !== undefined) return choice;
      return searching || group.rows.some(sessionIsSelected);
    },
    [toggled, searching, sessionIsSelected]
  );

  const toggleGroup = useCallback(
    (group: RowGroup) => {
      if (group.title === undefined) return;
      const open = isGroupOpen(group);
      setToggled(new Map(toggled).set(group.key, !open));
    },
    [isGroupOpen, toggled, setToggled]
  );

  const foldedGroups = useMemo(
    () =>
      groups.map((group) =>
        isGroupOpen(group) ? group : { ...group, folded: true }
      ),
    [groups, isGroupOpen]
  );

  return { foldedGroups, toggleGroup };
}

// =============================================================================
// HOOK: useDropdownKeyboard
// =============================================================================

/**
 * What `Dropdown.Data` registers for the keyboard: the stops in render
 * order and what Enter and ArrowRight do to each. Read through a ref at
 * event time, so the handler never goes stale and the list never
 * re-renders the trigger.
 */
export interface ListModel {
  items: NavItem[];
  /** Enter, or a click: pick, run, flip, unfold or create. */
  activate: (item: NavItem) => void;
  /** ArrowRight: the row's secondary control. Returns whether it took the key. */
  secondary: (item: NavItem) => boolean;
  /** Escape: back one view. Returns whether there was one to leave. */
  back: () => boolean;
  /** The highlighted stop's index; -1 for none. */
  highlightedIndex: number;
  setHighlightedIndex: (index: number | ((prev: number) => number)) => void;
  /** The list closed: search fields report their text as cleared. */
  onClose: () => void;
}

/**
 * What Tab does while the list is open: `"walk"` moves the highlight
 * through the rows and wraps, for a field that must keep focus; `"leave"`
 * closes the list and lets focus move on, as a native menu does.
 */
export type DropdownTabKey = "walk" | "leave";

/** How the key arrived: from which kind of trigger, and whether letters type ahead. */
export interface DropdownKeyOptions {
  /** A text input: its letters are the filter, and Tab walks the rows. */
  typeIn: boolean;
  /** Letters jump the highlight to the row they start. */
  typeAhead: boolean;
  /**
   * A text field has focus (the type-in, or the search field): the left
   * and right arrows move its caret, so the list leaves them alone.
   */
  textField: boolean;
}

interface UseDropdownKeyboardProps {
  isOpen: boolean;
  setIsOpen: (open: boolean) => void;
  setIsKeyboardNav: (isKeyboard: boolean) => void;
  listRef: React.RefObject<ListModel>;
  /** The list's element: focus inside it returns to the trigger on close. */
  floatingRef: React.RefObject<HTMLElement | null>;
  focusTrigger: () => void;
  /** Overrides what Tab does, for every trigger of this dropdown. */
  tabKey?: DropdownTabKey;
}

/** The text a type-ahead matches: a row's title, or a custom row's first keyword. */
function rowLabel(row: DropdownRow): string {
  if (row.kind === "custom") return row.keywords?.[0] ?? "";
  return row.title;
}

const TYPE_AHEAD_RESET_MS = 500;

/** The caret sits at the end of a text field's value, with nothing selected. */
function caretAtEnd(field: HTMLElement): boolean {
  if (
    !(field instanceof HTMLInputElement) &&
    !(field instanceof HTMLTextAreaElement)
  ) {
    return true;
  }
  const end = field.value.length;
  return field.selectionStart === end && field.selectionEnd === end;
}

/**
 * Keyboard navigation for the list, the same for every trigger: Enter or
 * ArrowDown opens a closed list; open, the arrows and Tab walk the stops
 * and wrap around from the last row to the first, Enter activates the
 * highlighted stop, ArrowRight reaches a row's secondary control or
 * unfolds and enters a group, and Escape leaves a view or closes. A closed
 * list leaves Tab alone, so it moves on as normal.
 * Physical focus stays on the trigger or the search field; the highlight
 * moves and `aria-activedescendant` follows it. A handler that ran before
 * this one and cancelled the event keeps the key.
 */
export function useDropdownKeyboard({
  isOpen,
  setIsOpen,
  setIsKeyboardNav,
  listRef,
  floatingRef,
  focusTrigger,
  tabKey,
}: UseDropdownKeyboardProps) {
  // The letters typed in quick succession, when the last one came, and in
  // which open session. A pause starts a fresh prefix, so "ba" finds Banana
  // rather than cycling through the B's; so does a reopen.
  const typeAheadRef = useRef({ text: "", at: 0, session: 0 });
  const [openSession, setOpenSession] = useState({ isOpen, count: 0 });
  if (openSession.isOpen !== isOpen) {
    setOpenSession({ isOpen, count: openSession.count + 1 });
  }
  const session = openSession.count;

  // Escape belongs to an open list before anything around it: a dialog
  // listens for Escape on the document in the capture phase and would
  // otherwise take the key, leaving the list open and dismissing itself.
  // A listener on the window runs earlier still, so the list leaves a
  // view or closes and the key goes no further.
  useEventListener(
    isOpen && typeof window !== "undefined" && window,
    "keydown",
    (event) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      event.stopPropagation();
      if (listRef.current.back()) return;
      setIsOpen(false);
      setIsKeyboardNav(false);
      // Focus in the list (its search field, a control in a row) has
      // nowhere to go once the list leaves: back to the trigger.
      if (floatingRef.current?.contains(document.activeElement)) focusTrigger();
    },
    { capture: true }
  );

  // A disabled row is not a stop: the walk passes over it.
  const isStop = useCallback(
    (index: number) => {
      const item = listRef.current.items[index];
      return item !== undefined && !(item.kind === "row" && item.row.disabled);
    },
    [listRef]
  );

  // The stop after `prev`, wrapping from the last row to the first; from
  // nothing highlighted (-1) both directions enter the list.
  const next = useCallback(
    (prev: number) => {
      const count = listRef.current.items.length;
      let index = prev;
      for (let step = 0; step < count; step++) {
        index = index < count - 1 ? index + 1 : 0;
        if (isStop(index)) return index;
      }
      return -1;
    },
    [listRef, isStop]
  );
  const previous = useCallback(
    (prev: number) => {
      const count = listRef.current.items.length;
      let index = prev;
      for (let step = 0; step < count; step++) {
        index = index > 0 ? index - 1 : count - 1;
        if (isStop(index)) return index;
      }
      return -1;
    },
    [listRef, isStop]
  );

  // The next row, after the highlight and wrapping, whose label starts with
  // the typed letters; -1 when none does.
  const typeAheadMatch = useCallback(
    (text: string) => {
      const { items, highlightedIndex } = listRef.current;
      const count = items.length;
      for (let step = 1; step <= count; step++) {
        const index = (highlightedIndex + step) % count;
        const item = items[index];
        if (!item || item.kind !== "row" || item.row.disabled) continue;
        if (rowLabel(item.row).toLowerCase().startsWith(text)) return index;
      }
      return -1;
    },
    [listRef]
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLElement>, options: DropdownKeyOptions) => {
      if (e.defaultPrevented) return;
      const { highlightedIndex, setHighlightedIndex } = listRef.current;
      const tab = tabKey ?? (options.typeIn ? "walk" : "leave");
      switch (e.key) {
        case "ArrowDown":
          e.preventDefault();
          setIsKeyboardNav(true);
          if (!isOpen) {
            // Opening lands on the first enabled stop.
            setIsOpen(true);
            setHighlightedIndex(next(-1));
          } else {
            setHighlightedIndex(next);
          }
          break;
        case "ArrowUp":
          e.preventDefault();
          setIsKeyboardNav(true);
          if (isOpen) setHighlightedIndex(previous);
          break;
        case "ArrowRight": {
          if (!isOpen) break;
          const { items } = listRef.current;
          const item = items[highlightedIndex];
          if (!item) break;
          // On a group's title: unfold it, or step into its first row.
          if (item.kind === "group" && !options.textField) {
            e.preventDefault();
            if (item.group.folded) {
              listRef.current.activate(item);
            } else {
              // The first enabled row of this group, if it has one.
              for (
                let index = highlightedIndex + 1;
                index < items.length;
                index++
              ) {
                const stop = items[index];
                if (stop?.kind !== "row" || stop.group !== item.group) break;
                if (stop.row.disabled) continue;
                setIsKeyboardNav(true);
                setHighlightedIndex(index);
                break;
              }
            }
            break;
          }
          // Otherwise only a row with a secondary control takes the key. A
          // text field keeps it for its caret, until the caret reaches the
          // end of the text.
          if (options.textField && !caretAtEnd(e.currentTarget)) break;
          if (listRef.current.secondary(item)) e.preventDefault();
          break;
        }
        case "Tab":
          if (!isOpen) break;
          if (tab === "leave") {
            // The list closes and focus moves on: the key keeps its default.
            setIsOpen(false);
            setIsKeyboardNav(false);
            break;
          }
          // Inside the list Tab walks the stops, both ways, wrapping.
          e.preventDefault();
          setIsKeyboardNav(true);
          setHighlightedIndex(e.shiftKey ? previous : next);
          break;
        case "Enter": {
          if (!isOpen) {
            e.preventDefault();
            setIsOpen(true);
            setHighlightedIndex(-1);
            break;
          }
          // Always prevent default and stop propagation when the list is
          // open, so the key never reaches an enclosing form.
          e.preventDefault();
          e.stopPropagation();
          const item = listRef.current.items[highlightedIndex];
          if (item) listRef.current.activate(item);
          break;
        }
        case "Escape":
          e.preventDefault();
          // Inside a view, Escape leaves it; at the root it closes.
          if (isOpen && listRef.current.back()) break;
          setIsOpen(false);
          setIsKeyboardNav(false);
          break;
        default: {
          // Type-ahead: a letter jumps to the row it starts. Only on a
          // trigger with nothing to type into; a type-in's letters filter.
          if (!options.typeAhead || !isOpen) break;
          if (e.key.length !== 1 || e.ctrlKey || e.metaKey || e.altKey) break;
          const now = e.timeStamp;
          const last = typeAheadRef.current;
          const fresh =
            last.session !== session || now - last.at >= TYPE_AHEAD_RESET_MS;
          const text = (fresh ? "" : last.text) + e.key.toLowerCase();
          typeAheadRef.current = { text, at: now, session };
          const index = typeAheadMatch(text);
          if (index < 0) break;
          e.preventDefault();
          setIsKeyboardNav(true);
          setHighlightedIndex(index);
          break;
        }
      }
    },
    [
      isOpen,
      listRef,
      tabKey,
      next,
      previous,
      typeAheadMatch,
      session,
      setIsOpen,
      setIsKeyboardNav,
    ]
  );

  return { handleKeyDown };
}

// =============================================================================
// HOOK: useDropdownOverlay
// =============================================================================

/** A rectangle to position against, like a text caret: no element needed. */
export interface DropdownVirtualAnchor {
  getBoundingClientRect: () => DOMRect;
  /** An element in the same scroll context, so the list follows it. */
  contextElement?: Element;
}

/** How far the list reaches past the anchor on its aligned side, in px. */
const PUNCH_OUT_PX = 6;

interface UseDropdownOverlayProps {
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Runs when a call closes the list, before `onOpenChange`. */
  onClose: () => void;
  /** A disabled dropdown never opens, from a click or a key alike. */
  disabled: boolean;
  virtualAnchor?: DropdownVirtualAnchor;
  /** A fixed contextual-menu width; left out, the list matches its anchor. */
  width?: DropdownWidth;
  align: DropdownAlign;
  side: DropdownSide;
}

/**
 * Everything the overlay shares across triggers: open, highlight and
 * keyboard-nav state with their close-reset, the floating-ui positioning
 * (the anchor's width, flip and shift), the refs, and outside-click
 * dismissal scoped to the reference element, its label and the portal.
 */
export function useDropdownOverlay({
  open: openProp,
  onOpenChange,
  onClose,
  disabled,
  virtualAnchor,
  width,
  align,
  side,
}: UseDropdownOverlayProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  // Disabling closes an open list, and it stays closed when enabled again.
  if (disabled && uncontrolledOpen) setUncontrolledOpen(false);
  const isOpen = !disabled && (openProp ?? uncontrolledOpen);
  // Read at event time, so a functional update sees the latest state in
  // controlled and uncontrolled mode alike.
  const isOpenRef = useRef(isOpen);
  // Set when a call closed the list and already ran the close work.
  const closeHandledRef = useRef(false);
  // A close that no call made (disabling, or the parent's `open`) still
  // clears the search fields, and disabling tells the parent it closed.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the open state to the ref setIsOpen reads at event time, and reports closes no call made to the parent's onOpenChange and the search fields' onChange
  useLayoutEffect(() => {
    const wasOpen = isOpenRef.current;
    isOpenRef.current = isOpen;
    if (wasOpen === isOpen) return;
    const handled = closeHandledRef.current;
    closeHandledRef.current = false;
    if (isOpen || handled) return;
    onClose();
    if (disabled) onOpenChange?.(false);
  }, [isOpen, disabled, onClose, onOpenChange]);
  const setIsOpen = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) => {
      const resolved =
        typeof next === "function" ? next(isOpenRef.current) : next;
      if (resolved === isOpenRef.current) return;
      if (resolved && disabled) return;
      if (openProp === undefined) setUncontrolledOpen(resolved);
      if (!resolved) {
        closeHandledRef.current = true;
        onClose();
      }
      onOpenChange?.(resolved);
    },
    [openProp, onOpenChange, onClose, disabled]
  );

  const [isKeyboardNav, setIsKeyboardNav] = useState(false);

  // The element the list positions against and measures: the anchor when
  // there is one, otherwise the trigger that opened it.
  const anchorRef = useRef<HTMLElement | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  // Every mounted trigger: a click on any of them is inside, so it toggles
  // rather than dismissing the list and then reopening it.
  const triggersRef = useRef(new Set<HTMLElement>());
  const referenceRef = useRef<HTMLElement | null>(null);
  // A wrapping <label> is part of the reference's hit area: the browser
  // forwards its clicks to the input, so it must not count as outside.
  const labelRef = useRef<HTMLElement | null>(null);
  const floatingRef = useRef<HTMLDivElement | null>(null);

  // Reset keyboard nav when the list closes, including when disabling
  // closes it under a parent that still holds `open`.
  const [wasOpen, setWasOpen] = useState(isOpen);
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen);
    if (!isOpen) setIsKeyboardNav(false);
  }

  // The width the view on top asks for; it beats `width` while set.
  const [viewWidth, setViewWidth] = useState<DropdownWidth>();
  const { refs, floatingStyles, isPositioned, placement, update } =
    useFloating<ReferenceType>({
      open: isOpen,
      // A virtual anchor beats the element references set below.
      elements: { reference: virtualAnchor },
      placement: `${side}-${align}`,
      middleware: [
        // Below or above the anchor, the list reaches 6px past it on its aligned side:
        // with its 4px inset and 1px border, the rows' bounding boxes then
        // align flush with the anchor's content, inside its own border.
        // Matched to the anchor it reaches 6px past both sides; a fixed width
        // includes that reach. A flyout beside the anchor lines its edge up
        // exactly. crossAxis is direction-aware, so RTL mirrors.
        offset({
          mainAxis: 4,
          crossAxis:
            side === "right"
              ? 0
              : align === "end"
                ? PUNCH_OUT_PX
                : -PUNCH_OUT_PX,
        }),
        flip(),
        shift({ padding: 8 }),
        size(
          {
            padding: 8,
            apply({ rects, elements, availableWidth, availableHeight }) {
              // floating-ui compares middleware by source text, so `width` is
              // in the deps below for a change to be seen.
              // Inline, so a fixed width also beats the stylesheet's floor.
              // A fixed width never exceeds the space beside the anchor, so a
              // wide step still fits a narrow window.
              const fixedWidth = viewWidth ?? width;
              const fixed =
                fixedWidth === undefined
                  ? undefined
                  : `min(${contextualMenuWidthToCss(fixedWidth)}, ${availableWidth}px)`;
              elements.floating.style.setProperty(
                "--opal-dropdown-available-height",
                `${Math.max(0, availableHeight)}px`
              );
              Object.assign(
                elements.floating.style,
                fixed !== undefined
                  ? { width: fixed, minWidth: fixed }
                  : {
                      width: `${rects.reference.width + 2 * PUNCH_OUT_PX}px`,
                      // Back from a fixed width: the stylesheet's floor again.
                      minWidth: "",
                    }
              );
            },
          },
          [width, viewWidth]
        ),
      ],
      whileElementsMounted: autoUpdate,
    });
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- feeds the width to floating-ui's size middleware and re-measures the list
  useLayoutEffect(() => {
    update();
  }, [width, viewWidth, update]);
  const setReference = useCallback(
    (node: HTMLElement | null) => {
      referenceRef.current = node;
      labelRef.current = node?.closest("label") ?? null;
      if (!virtualAnchor) refs.setReference(node);
    },
    [refs, virtualAnchor]
  );

  const setAnchorRef = useCallback(
    (node: HTMLElement | null) => {
      anchorRef.current = node;
      setReference(node ?? triggerRef.current);
    },
    [setReference]
  );
  // The trigger that opened the list, or the last one mounted: it takes
  // focus back after a pick and anchors the list when nothing else does. A
  // trigger that is the control inside an Opal field (a type-in's <input>)
  // anchors to the field's chrome, so the list lines up with the field, not
  // with the control 7px inside it.
  const setTriggerRef = useCallback(
    (node: HTMLElement | null) => {
      triggerRef.current = node;
      if (anchorRef.current === null) {
        setReference(node?.closest<HTMLElement>(".opal-input") ?? node);
      }
    },
    [setReference]
  );
  // The active trigger unmounting hands over to another that is still
  // mounted, so a pick can still return focus and the list keeps an anchor.
  const releaseTriggerRef = useCallback(
    (node: HTMLElement | null) => {
      if (triggerRef.current !== node) return;
      const next =
        [...triggersRef.current].find((trigger) => trigger !== node) ?? null;
      setTriggerRef(next);
    },
    [setTriggerRef]
  );
  const registerTrigger = useCallback((node: HTMLElement) => {
    triggersRef.current.add(node);
  }, []);
  const unregisterTrigger = useCallback((node: HTMLElement) => {
    triggersRef.current.delete(node);
  }, []);
  const setFloatingRef = useCallback(
    (node: HTMLDivElement | null) => {
      floatingRef.current = node;
      refs.setFloating(node);
    },
    [refs]
  );
  const focusTrigger = useCallback(() => {
    triggerRef.current?.focus();
  }, []);

  // A mousedown anywhere else dismisses the list. Inside: the reference,
  // its wrapping label (otherwise a label click dismisses the list and the
  // forwarded click reopens it), the list, and every trigger.
  useEventListener(
    isOpen && typeof document !== "undefined" && document,
    "mousedown",
    (event) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      const inside = [
        referenceRef.current,
        labelRef.current,
        floatingRef.current,
        ...triggersRef.current,
      ].some((el) => el?.contains(target));
      if (inside) return;
      setIsOpen(false);
      setIsKeyboardNav(false);
    }
  );

  return {
    isOpen,
    setIsOpen,
    isKeyboardNav,
    setIsKeyboardNav,
    setViewWidth,
    setAnchorRef,
    setTriggerRef,
    releaseTriggerRef,
    registerTrigger,
    unregisterTrigger,
    focusTrigger,
    floatingRef,
    setFloatingRef,
    floatingStyles,
    isPositioned,
    // The edge the list grows from: its top, unless it was flipped above
    // the anchor or flies out beside it bottoms-aligned.
    anchoredEdge:
      placement.startsWith("top") ||
      (!placement.startsWith("bottom") && placement.endsWith("-end"))
        ? ("bottom" as const)
        : ("top" as const),
  };
}
