import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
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
import type {
  DropdownAlign,
  DropdownRow,
  DropdownSide,
  DropdownWidth,
  NavItem,
  RowGroup,
} from "@opal/components/dropdown/types";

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

  const latestIsSelected = useRef(isSelected);
  useEffect(() => {
    latestIsSelected.current = isSelected;
  });
  useEffect(() => {
    if (!isOpen) return;
    setSessionIsSelected(() => latestIsSelected.current);
    setToggled(new Map());
  }, [isOpen, searching, viewKey]);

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
  highlightedIndex: number;
  setHighlightedIndex: (index: number | ((prev: number) => number)) => void;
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
  highlightedIndex,
  setHighlightedIndex,
  setIsKeyboardNav,
  listRef,
  floatingRef,
  focusTrigger,
  tabKey,
}: UseDropdownKeyboardProps) {
  const typeAheadRef = useRef("");
  const typeAheadTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(typeAheadTimer.current), []);
  useEffect(() => {
    if (isOpen) return;
    window.clearTimeout(typeAheadTimer.current);
    typeAheadRef.current = "";
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      event.preventDefault();
      event.stopPropagation();
      if (listRef.current.back()) return;
      setIsOpen(false);
      setIsKeyboardNav(false);
      if (floatingRef.current?.contains(document.activeElement)) focusTrigger();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [isOpen, listRef, floatingRef, focusTrigger, setIsOpen, setIsKeyboardNav]);

  const isStop = useCallback(
    (index: number) => {
      const item = listRef.current.items[index];
      return item !== undefined && !(item.kind === "row" && item.row.disabled);
    },
    [listRef]
  );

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

  const typeAheadMatch = useCallback(
    (text: string) => {
      const { items } = listRef.current;
      const count = items.length;
      for (let step = 1; step <= count; step++) {
        const index = (highlightedIndex + step) % count;
        const item = items[index];
        if (!item || item.kind !== "row" || item.row.disabled) continue;
        if (rowLabel(item.row).toLowerCase().startsWith(text)) return index;
      }
      return -1;
    },
    [listRef, highlightedIndex]
  );

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLElement>, options: DropdownKeyOptions) => {
      if (e.defaultPrevented) return;
      const tab = tabKey ?? (options.typeIn ? "walk" : "leave");
      switch (e.key) {
        case "ArrowDown":
          e.preventDefault();
          setIsKeyboardNav(true);
          if (!isOpen) {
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
          if (item.kind === "group" && !options.textField) {
            e.preventDefault();
            if (item.group.folded) {
              listRef.current.activate(item);
            } else {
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
          if (options.textField && !caretAtEnd(e.currentTarget)) break;
          if (listRef.current.secondary(item)) e.preventDefault();
          break;
        }
        case "Tab":
          if (!isOpen) break;
          if (tab === "leave") {
            setIsOpen(false);
            setIsKeyboardNav(false);
            break;
          }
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
          e.preventDefault();
          e.stopPropagation();
          const item = listRef.current.items[highlightedIndex];
          if (item) listRef.current.activate(item);
          break;
        }
        case "Escape":
          e.preventDefault();
          if (isOpen && listRef.current.back()) break;
          setIsOpen(false);
          setIsKeyboardNav(false);
          break;
        default: {
          if (!options.typeAhead || !isOpen) break;
          if (e.key.length !== 1 || e.ctrlKey || e.metaKey || e.altKey) break;
          window.clearTimeout(typeAheadTimer.current);
          typeAheadRef.current += e.key.toLowerCase();
          typeAheadTimer.current = window.setTimeout(() => {
            typeAheadRef.current = "";
          }, TYPE_AHEAD_RESET_MS);
          const index = typeAheadMatch(typeAheadRef.current);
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
      highlightedIndex,
      listRef,
      tabKey,
      next,
      previous,
      typeAheadMatch,
      setIsOpen,
      setHighlightedIndex,
      setIsKeyboardNav,
    ]
  );

  return { handleKeyDown };
}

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
  disabled,
  virtualAnchor,
  width,
  align,
  side,
}: UseDropdownOverlayProps) {
  const [uncontrolledOpen, setUncontrolledOpen] = useState(false);
  const isOpen = openProp ?? uncontrolledOpen;
  const isOpenRef = useRef(isOpen);
  useLayoutEffect(() => {
    isOpenRef.current = isOpen;
  }, [isOpen]);
  const setIsOpen = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) => {
      const resolved =
        typeof next === "function" ? next(isOpenRef.current) : next;
      if (resolved === isOpenRef.current) return;
      if (resolved && disabled) return;
      if (openProp === undefined) setUncontrolledOpen(resolved);
      onOpenChange?.(resolved);
    },
    [openProp, onOpenChange, disabled]
  );
  useEffect(() => {
    if (disabled) setIsOpen(false);
  }, [disabled, setIsOpen]);

  const [highlightedIndex, setHighlightedIndex] = useState(-1);
  const [isKeyboardNav, setIsKeyboardNav] = useState(false);

  const anchorRef = useRef<HTMLElement | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const triggersRef = useRef(new Set<HTMLElement>());
  const referenceRef = useRef<HTMLElement | null>(null);
  // A wrapping <label> is part of the reference's hit area: the browser
  // forwards its clicks to the input, so it must not count as outside.
  const labelRef = useRef<HTMLElement | null>(null);
  const floatingRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!isOpen || disabled) {
      setHighlightedIndex(-1);
      setIsKeyboardNav(false);
    }
  }, [isOpen, disabled]);

  const { refs, floatingStyles, isPositioned, placement, update } =
    useFloating<ReferenceType>({
      open: isOpen,
      placement: `${side}-${align}`,
      middleware: [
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
              const fixed =
                width === undefined
                  ? undefined
                  : `min(${contextualMenuWidthToCss(width)}, ${availableWidth}px)`;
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
                      minWidth: "",
                    }
              );
            },
          },
          [width]
        ),
      ],
      whileElementsMounted: autoUpdate,
    });
  useLayoutEffect(() => {
    update();
  }, [width, update]);

  const setReference = useCallback(
    (node: HTMLElement | null) => {
      referenceRef.current = node;
      labelRef.current = node?.closest("label") ?? null;
      if (!virtualAnchor) refs.setReference(node);
    },
    [refs, virtualAnchor]
  );
  useEffect(() => {
    if (virtualAnchor) refs.setReference(virtualAnchor);
  }, [refs, virtualAnchor]);

  const setAnchorRef = useCallback(
    (node: HTMLElement | null) => {
      anchorRef.current = node;
      setReference(node ?? triggerRef.current);
    },
    [setReference]
  );
  const setTriggerRef = useCallback(
    (node: HTMLElement | null) => {
      triggerRef.current = node;
      if (anchorRef.current === null) {
        setReference(node?.closest<HTMLElement>(".opal-input") ?? node);
      }
    },
    [setReference]
  );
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

  useEffect(() => {
    if (!isOpen) return;
    const onMouseDown = (event: MouseEvent) => {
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
    };
    document.addEventListener("mousedown", onMouseDown);
    return () => document.removeEventListener("mousedown", onMouseDown);
  }, [isOpen, setIsOpen]);

  return {
    isOpen,
    setIsOpen,
    highlightedIndex,
    setHighlightedIndex,
    isKeyboardNav,
    setIsKeyboardNav,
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
    anchoredEdge:
      placement.startsWith("top") ||
      (!placement.startsWith("bottom") && placement.endsWith("-end"))
        ? ("bottom" as const)
        : ("top" as const),
  };
}
