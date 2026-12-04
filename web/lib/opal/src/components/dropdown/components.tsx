"use client";

import "@opal/components/dropdown/styles.css";
import React, {
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Slot } from "@radix-ui/react-slot";
import { useOpalStrings } from "@opal/strings";
import {
  DropdownContext,
  DropdownViewsContext,
  useDropdownContext,
  type DropdownContextValue,
  type DropdownTriggerProps,
} from "@opal/components/dropdown/context";
import {
  useDropdownKeyboard,
  useDropdownOverlay,
  useFoldedGroups,
  type DropdownTabKey,
  type DropdownVirtualAnchor,
  type ListModel,
} from "@opal/components/dropdown/hooks";
import {
  buildNavItems,
  filterGroups,
  flattenGroups,
  isOption,
  navItemElementId,
  normalizeItems,
  optionMatchesExactly,
  rowElementId,
  rowKey,
  viewKey,
} from "@opal/components/dropdown/model";
import { DropdownList } from "@opal/components/dropdown/list";
import type {
  DropdownAlign,
  DropdownSide,
  DropdownWidth,
  DropdownItem,
  DropdownMenuItem,
  DropdownMode,
  DropdownOption,
  DropdownRow,
  DropdownSizePreset,
  DropdownSearch,
  DropdownView,
  DropdownViews,
  NavItem,
  RowGroup,
} from "@opal/components/dropdown/types";

// ---------------------------------------------------------------------------
// Dropdown
// ---------------------------------------------------------------------------

interface DropdownProps {
  /** Controlled open state. */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  /** A disabled dropdown never opens; disabling an open one closes it. */
  disabled?: boolean;
  /**
   * Prefix for the list's and the rows' element ids, so a form field can
   * tie its label and messages to them. Generated when left out.
   */
  id?: string;
  /**
   * A rectangle to position against instead of an element, like a text
   * caret. Takes precedence over `Dropdown.Anchor` and the trigger.
   */
  virtualAnchor?: DropdownVirtualAnchor;
  /**
   * A fixed width on the Tailwind scale, one of the contextual-menu steps
   * in sizes.css (60 is 15rem), punch-out included. Left out, the list
   * matches its anchor's width and reaches 6px past it on each side, never
   * narrower than 17.5rem.
   */
  width?: DropdownWidth;
  /**
   * The anchor edge the list lines up with. Below the anchor it reaches 6px
   * past that edge; beside it, it lines up exactly.
   * @default "start"
   */
  align?: DropdownAlign;
  /**
   * Below the anchor, above it, or a flyout to its right (the opposite
   * side when there is no room). A flyout lines up its `align` edge with
   * the anchor's.
   * @default "bottom"
   */
  side?: DropdownSide;
  /**
   * What Tab does while the list is open. By default a type-in trigger
   * walks the rows and any other trigger closes the list and lets focus
   * move on; set it to make every trigger behave one way.
   */
  tabKey?: DropdownTabKey;
  children: React.ReactNode;
}

const EMPTY_LIST: ListModel = {
  items: [],
  activate: () => {},
  secondary: () => false,
  back: () => false,
  highlightedIndex: -1,
  setHighlightedIndex: () => {},
  onClose: () => {},
};

/**
 * A floating list under a trigger, with the keyboard, search, groups and
 * folding handled once for every trigger. Compose it from `Dropdown.Trigger`
 * (what opens it and takes the keyboard), an optional `Dropdown.Anchor`
 * (what it positions against, when that is not the trigger) and
 * `Dropdown.Data` (the rows, as data).
 */
function Dropdown({
  open,
  onOpenChange,
  disabled = false,
  id: idProp,
  virtualAnchor,
  width,
  align = "start",
  side = "bottom",
  tabKey,
  children,
}: DropdownProps) {
  const autoId = useId();
  const id = idProp ?? `dropdown-${autoId}`;
  const [mode, setMode] = useState<DropdownMode>("picker");
  const listRef = useRef<ListModel>(EMPTY_LIST);
  const handleClose = useCallback(() => listRef.current.onClose(), []);
  const overlay = useDropdownOverlay({
    open,
    onOpenChange,
    onClose: handleClose,
    disabled,
    virtualAnchor,
    width,
    align,
    side,
  });
  const { isOpen, setIsOpen, setIsKeyboardNav } = overlay;
  // `Dropdown.Data` owns the highlight, as it owns the stops it indexes.
  const setHighlightedIndex = useCallback(
    (index: number | ((prev: number) => number)) =>
      listRef.current.setHighlightedIndex(index),
    []
  );

  const [activeId, setActiveId] = useState<string | undefined>(undefined);

  const { handleKeyDown } = useDropdownKeyboard({
    isOpen,
    setIsOpen,
    setIsKeyboardNav,
    listRef,
    floatingRef: overlay.floatingRef,
    focusTrigger: overlay.focusTrigger,
    tabKey,
  });

  const getTriggerProps = useCallback(
    ({
      typeIn,
      nativeButton = false,
    }: {
      typeIn: boolean;
      nativeButton?: boolean;
    }): DropdownTriggerProps => ({
      // A picker's trigger is the combobox, unless it is a <button>: a
      // combobox takes no name from its content, so a button would lose
      // its name. A button keeps its role, with the popup it owns.
      role: mode === "picker" && !nativeButton ? "combobox" : undefined,
      "aria-expanded": isOpen,
      "aria-haspopup": mode === "picker" ? "listbox" : "menu",
      "aria-controls": `${id}-listbox`,
      "aria-activedescendant": isOpen ? activeId : undefined,
      "aria-autocomplete": typeIn ? "list" : undefined,
      // A type-in's letters are its filter; any other trigger types ahead.
      onKeyDown: (event) =>
        handleKeyDown(event, { typeIn, typeAhead: !typeIn, textField: typeIn }),
    }),
    [mode, isOpen, activeId, id, handleKeyDown]
  );

  const value = useMemo<DropdownContextValue>(
    () => ({
      id,
      disabled,
      isOpen,
      setIsOpen,
      setHighlightedIndex,
      isKeyboardNav: overlay.isKeyboardNav,
      setIsKeyboardNav,
      setAnchorRef: overlay.setAnchorRef,
      setTriggerRef: overlay.setTriggerRef,
      releaseTriggerRef: overlay.releaseTriggerRef,
      registerTrigger: overlay.registerTrigger,
      unregisterTrigger: overlay.unregisterTrigger,
      focusTrigger: overlay.focusTrigger,
      floatingRef: overlay.floatingRef,
      setFloatingRef: overlay.setFloatingRef,
      floatingStyles: overlay.floatingStyles,
      isPositioned: overlay.isPositioned,
      anchoredEdge: overlay.anchoredEdge,
      listRef,
      mode,
      setMode,
      setViewWidth: overlay.setViewWidth,
      activeId,
      setActiveId,
      handleKeyDown,
      getTriggerProps,
    }),
    [
      id,
      disabled,
      isOpen,
      setIsOpen,
      setHighlightedIndex,
      overlay.isKeyboardNav,
      setIsKeyboardNav,
      overlay.setAnchorRef,
      overlay.setTriggerRef,
      overlay.releaseTriggerRef,
      overlay.registerTrigger,
      overlay.unregisterTrigger,
      overlay.focusTrigger,
      overlay.floatingRef,
      overlay.setFloatingRef,
      overlay.floatingStyles,
      overlay.isPositioned,
      overlay.anchoredEdge,
      mode,
      overlay.setViewWidth,
      activeId,
      handleKeyDown,
      getTriggerProps,
    ]
  );

  return (
    <DropdownContext.Provider value={value}>
      {children}
    </DropdownContext.Provider>
  );
}

// ---------------------------------------------------------------------------
// Dropdown.Anchor
// ---------------------------------------------------------------------------

interface DropdownAnchorProps {
  /** Merge onto the child element instead of rendering a wrapper. */
  asChild?: boolean;
  children: React.ReactNode;
}

/**
 * The element the list positions against and matches in width, when that
 * is not the trigger: a whole field whose trigger is one control inside it,
 * or a row opened from a button at its end. Left out, the trigger anchors.
 */
function DropdownAnchor({ asChild, children }: DropdownAnchorProps) {
  const { setAnchorRef } = useDropdownContext();
  const Component = asChild ? Slot : "div";
  return <Component ref={setAnchorRef}>{children}</Component>;
}

// ---------------------------------------------------------------------------
// Dropdown.Trigger
// ---------------------------------------------------------------------------

/**
 * What a click does: `"toggle"` opens and closes, like a button; `"open"`
 * only opens, like a type-in whose second click must not close the list;
 * `"none"` leaves clicks to the child.
 */
type DropdownTriggerBehavior = "toggle" | "open" | "none";

interface DropdownTriggerElementProps {
  /** Merge onto the child element instead of rendering a `<button>`. */
  asChild?: boolean;
  /**
   * The trigger is a text input whose text filters the list (pass the text
   * to `Dropdown.Data` as `query`). Announces list autocomplete and opens
   * on click instead of toggling.
   */
  typeIn?: boolean;
  /** @default `"open"` for a type-in, `"toggle"` otherwise */
  behavior?: DropdownTriggerBehavior;
  children: React.ReactNode;
}

/**
 * The element that holds focus and takes the keyboard: arrows walk the
 * list, Enter activates, Escape closes. It also carries the ids that tie
 * it to the list, and for a picker the combobox role. A dropdown may have
 * several triggers; the one that opened the list anchors it and takes
 * focus back.
 */
function DropdownTrigger({
  asChild,
  typeIn = false,
  behavior = typeIn ? "open" : "toggle",
  children,
}: DropdownTriggerElementProps) {
  const {
    disabled,
    setIsOpen,
    setHighlightedIndex,
    setTriggerRef,
    releaseTriggerRef,
    registerTrigger,
    unregisterTrigger,
    getTriggerProps,
  } = useDropdownContext();
  const nodeRef = useRef<HTMLElement | null>(null);
  // Whether the element is a <button>: known once it mounts, and it decides
  // the role the trigger carries.
  const [nativeButton, setNativeButton] = useState(false);
  const ref = useCallback(
    (node: HTMLElement | null) => {
      if (node) {
        nodeRef.current = node;
        setNativeButton(node.tagName === "BUTTON");
        registerTrigger(node);
        setTriggerRef(node);
      } else {
        if (nodeRef.current) unregisterTrigger(nodeRef.current);
        releaseTriggerRef(nodeRef.current);
        nodeRef.current = null;
      }
    },
    [setTriggerRef, releaseTriggerRef, registerTrigger, unregisterTrigger]
  );
  // This trigger is the one in use: it anchors the list and takes focus back.
  const claim = () => setTriggerRef(nodeRef.current);

  const triggerProps = getTriggerProps({ typeIn, nativeButton });
  const onKeyDown = (event: React.KeyboardEvent<HTMLElement>) => {
    if (disabled) return;
    claim();
    triggerProps.onKeyDown(event);
  };
  const onClick = (event: React.MouseEvent) => {
    if (behavior === "none" || disabled || event.defaultPrevented) return;
    claim();
    if (behavior === "open") {
      setIsOpen(true);
      return;
    }
    setIsOpen((prev) => {
      if (!prev) setHighlightedIndex(-1);
      return !prev;
    });
  };

  const Component = asChild ? Slot : "button";
  return (
    <Component
      ref={ref}
      {...(asChild ? {} : { type: "button" as const })}
      {...triggerProps}
      onKeyDown={onKeyDown}
      onClick={onClick}
    >
      {children}
    </Component>
  );
}

// ---------------------------------------------------------------------------
// Dropdown.Data
// ---------------------------------------------------------------------------

interface DropdownDataBaseProps {
  /** Typography and spacing for built-in rows. Defaults to `"main-ui"`. */
  sizePreset?: DropdownSizePreset;
  /** Names the list for assistive technology. */
  label?: string;
  /**
   * A type-in trigger's text. Filters the rows by title, value and
   * keywords. A group whose title matches keeps all its rows.
   */
  query?: string;
  /**
   * A search field pinned above the rows, for a trigger with nothing to
   * type. It takes focus when the list opens; Escape hands focus back to
   * the trigger. `onChange` reports the text, and `""` when the list closes.
   */
  search?: DropdownSearch;
  /**
   * Text whose exact match (an option's value or title) also reads as
   * selected, for a type-in whose text is the pick before it is committed.
   * The first match only.
   */
  exactText?: string;
  /**
   * Move the highlight to the option the query matches exactly, unless the
   * keyboard is driving. A type-in combobox behaviour.
   */
  highlightExactQuery?: boolean;
  /**
   * A create row pinned first, showing `text`; a click or Enter commits it.
   * Shown only while given.
   */
  create?: { text: string; onCreate: (text: string) => void };
  /**
   * Rows the query filtered out stay, under a group with this title, so a
   * search narrows the list without hiding the rest.
   */
  otherOptionsTitle?: string;
  /** Max height of the list in CSS units. Defaults to 15rem. */
  maxHeight?: string;
  /** What the list says when a search matches nothing. Opal's own text when left out. */
  noMatchText?: string;
  /**
   * The rows scrolled near their end. `shown` is the options on show, a
   * folded group's rows left out, so a caller pages in only what is being
   * read.
   */
  onReachEnd?: (shown: DropdownOption[]) => void;
  /**
   * Secondary views by key, rebuilt every render like `items`, so a view
   * on the stack shows its latest rows (a toggle's `checked`, fresh search
   * results). `views.push("key")` opens one; a pushed object with a `key`
   * found here is refreshed from it too.
   */
  views?: Record<string, DropdownView>;
}

type DropdownPickerProps = DropdownDataBaseProps & {
  /** The rows: options, other rows and groups, in order. */
  items: DropdownItem[];
  /** A click or Enter on an option. What a pick means is the caller's. */
  onSelect: (option: DropdownOption, views: DropdownViews) => void;
  /**
   * Close after a pick.
   * @default true for a single `value`, false for `values`
   */
  closeOnSelect?: boolean;
};

/**
 * A picker: something is selected. With `value` one row reads as
 * selected; with `values` every one does, and the list stays open for
 * more picks.
 */
type DropdownSinglePickerProps = DropdownPickerProps & {
  value: string;
  values?: never;
};
type DropdownMultiPickerProps = DropdownPickerProps & {
  values: ReadonlySet<string>;
  value?: never;
};

/** A menu: commands, toggles and custom rows. Nothing is selected, so no options. */
type DropdownMenuProps = DropdownDataBaseProps & {
  items: DropdownMenuItem[];
  value?: never;
  values?: never;
  onSelect?: never;
  closeOnSelect?: never;
};

type DropdownDataProps =
  | DropdownSinglePickerProps
  | DropdownMultiPickerProps
  | DropdownMenuProps;

/** A view on the stack, with what it needs to be left again. */
interface ViewEntry {
  view: DropdownView;
  /** The registry key it was pushed by, or the view's own. */
  key: string | undefined;
  /** The stop whose handler pushed it: the highlight returns there. */
  returnTo: string | undefined;
  /** The view's own search text, kept while it is on the stack. */
  searchText: string;
}

/**
 * A stacked view as it stands: from the registry when its key is there, so
 * it shows the caller's latest rows; else as it was pushed.
 */
function resolveView(
  entry: ViewEntry,
  registry: Record<string, DropdownView> | undefined
): DropdownView {
  return (entry.key !== undefined && registry?.[entry.key]) || entry.view;
}

/** Where the highlight goes once the stops reflect a view change. */
type PendingHighlight =
  | { kind: "none" }
  | { kind: "first" }
  | { kind: "id"; id: string | undefined };

/**
 * The rows, as data, and the list that renders them in a portal. Filters by
 * the trigger's text or its own search field, folds groups, keeps the
 * keyboard order in step with what is on show, and marks the selection.
 * With a `value` or `values` it is a picker (a listbox); without, a menu.
 * Holds the view stack: a row handler may push a view whose rows replace
 * these in place.
 */
function DropdownData(props: DropdownDataProps) {
  const {
    items: rootItems,
    sizePreset = "main-ui",
    label,
    query,
    search: rootSearch,
    exactText: rootExactText,
    highlightExactQuery: rootHighlightExactQuery = false,
    create: rootCreate,
    otherOptionsTitle: rootOtherOptionsTitle,
    maxHeight,
    noMatchText,
    onReachEnd,
    views: viewRegistry,
    value,
    values,
    onSelect,
  } = props;
  const isPicker = value !== undefined || values !== undefined;
  const closeOnSelect = props.closeOnSelect ?? values === undefined;
  const {
    id,
    disabled,
    isOpen,
    setIsOpen,
    isKeyboardNav,
    setIsKeyboardNav,
    focusTrigger,
    floatingRef,
    setFloatingRef,
    floatingStyles,
    isPositioned,
    anchoredEdge,
    listRef,
    mode,
    setMode,
    setViewWidth,
    setActiveId,
    handleKeyDown,
  } = useDropdownContext();
  const strings = useOpalStrings();

  // The trigger reads the mode for its role, before the first paint.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes Data's picker or menu mode to the Dropdown root, whose triggers render before Data
  useLayoutEffect(() => {
    setMode(isPicker ? "picker" : "menu");
  }, [isPicker, setMode]);

  // The view stack. The top view's rows and search replace the root's; the
  // root-only features (the trigger's query, create, other options, exact
  // text) wait underneath. The stack empties with the list.
  const [stack, setStack] = useState<ViewEntry[]>([]);
  const [viewDirection, setViewDirection] = useState<"forward" | "back">(
    "forward"
  );
  const top = stack[stack.length - 1];
  const topView = top ? resolveView(top, viewRegistry) : undefined;
  const currentViewKey =
    top && topView
      ? viewKey({ ...topView, key: top.key }, stack.length)
      : "root";
  const items = topView ? topView.items : rootItems;
  // The view on top may size the list; the root takes it back. Not while
  // closing: the stack resets under the exit fade, and the width must not
  // snap with it. The next open starts at the root and sets it then.
  const topWidth = topView?.width;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- feeds the view's width to floating-ui's size middleware, which measures the list
  useLayoutEffect(() => {
    if (isOpen) setViewWidth(topWidth);
  }, [isOpen, topWidth, setViewWidth]);
  const search = topView ? topView.search : rootSearch;
  const create = top ? undefined : rootCreate;
  const otherOptionsTitle = top ? undefined : rootOtherOptionsTitle;
  const exactText = top ? undefined : rootExactText;
  const highlightExactQuery = top ? false : rootHighlightExactQuery;

  // Search text is transient and per view: the root's clears with the list,
  // a view's leaves with the view. Each reports `""` as it goes.
  const [rootSearchText, setRootSearchText] = useState("");
  const rootSearchOnChange = rootSearch?.onChange;
  const rootHasSearch = rootSearch !== undefined;
  const onClose = () => {
    rootSearchOnChange?.("");
    for (const entry of stack) {
      resolveView(entry, viewRegistry).search?.onChange?.("");
    }
    // Closing from a view lands on the root: without a search field there,
    // focus goes back to the trigger.
    if (stack.length > 0 && !rootHasSearch) focusTrigger();
  };

  // The highlighted stop. After a view change it waits for the new view's
  // stops: `pending` says where it lands, until the highlight moves.
  const [highlight, setHighlight] = useState<{
    index: number;
    pending: PendingHighlight | null;
  }>({ index: -1, pending: null });
  const setHighlightedIndex = useCallback(
    (next: number | ((prev: number) => number)) =>
      setHighlight({
        index:
          typeof next === "function"
            ? next(listRef.current.highlightedIndex)
            : next,
        pending: null,
      }),
    [listRef]
  );

  // Closing ends the session: the search text, the views and the highlight.
  const [wasOpen, setWasOpen] = useState(isOpen);
  if (wasOpen !== isOpen) {
    setWasOpen(isOpen);
    if (!isOpen) {
      setRootSearchText("");
      if (stack.length > 0) setStack([]);
      setHighlight({ index: -1, pending: null });
    }
  }
  const searchText = top ? top.searchText : rootSearchText;
  const atRoot = stack.length === 0;
  const setSearchText = useCallback(
    (next: string) => {
      if (atRoot) {
        setRootSearchText(next);
        return;
      }
      setStack((prev) =>
        prev.map((entry, index) =>
          index === prev.length - 1 ? { ...entry, searchText: next } : entry
        )
      );
    },
    [atRoot]
  );
  const filterText = top
    ? top.searchText
    : (query ?? (rootSearch ? rootSearchText : ""));
  const searching = filterText.trim() !== "";

  // The view stack as the rows see it. A handler that pushes or pops keeps
  // the list open; the highlight follows the keyboard into the new view,
  // or back to the row that pushed it.
  const activatingRef = useRef<string | undefined>(undefined);
  const movedRef = useRef(false);
  // A view without a search field hands focus back to the trigger, so the
  // field that just left does not drop focus on the body.
  const enterView = useCallback(
    (nextKey: string, nextHasSearch: boolean) => {
      if (nextKey !== currentViewKey && !nextHasSearch) focusTrigger();
    },
    [currentViewKey, focusTrigger]
  );
  // `keyboard`: Escape counts as the keyboard, whatever typing in the
  // search field left the flag at.
  const popView = useCallback(
    (keyboard: boolean) => {
      const leaving = stack[stack.length - 1];
      if (!leaving) return;
      movedRef.current = true;
      resolveView(leaving, viewRegistry).search?.onChange?.("");
      setStack((prev) => prev.slice(0, -1));
      setViewDirection("back");
      const pending: PendingHighlight = keyboard
        ? { kind: "id", id: leaving.returnTo }
        : { kind: "none" };
      setHighlight((prev) => ({ ...prev, pending }));
      const below = stack.length > 1 ? stack[stack.length - 2] : undefined;
      if (below) {
        const belowView = resolveView(below, viewRegistry);
        enterView(
          viewKey({ ...belowView, key: below.key }, stack.length - 1),
          belowView.search !== undefined
        );
      } else {
        enterView("root", rootHasSearch);
      }
    },
    [stack, viewRegistry, rootHasSearch, enterView]
  );
  const views = useMemo<DropdownViews>(
    () => ({
      push: (viewOrKey) => {
        const view =
          typeof viewOrKey === "string" ? viewRegistry?.[viewOrKey] : viewOrKey;
        if (!view) {
          throw new Error(
            `Dropdown.Data has no view "${String(viewOrKey)}" in \`views\`.`
          );
        }
        movedRef.current = true;
        const key = typeof viewOrKey === "string" ? viewOrKey : view.key;
        const entry: ViewEntry = {
          view,
          key,
          returnTo: activatingRef.current,
          searchText: "",
        };
        setStack((prev) => [...prev, entry]);
        setViewDirection("forward");
        const pending: PendingHighlight = isKeyboardNav
          ? { kind: "first" }
          : { kind: "none" };
        setHighlight((prev) => ({ ...prev, pending }));
        const entered = resolveView(entry, viewRegistry);
        enterView(
          viewKey({ ...entered, key }, stack.length + 1),
          entered.search !== undefined
        );
      },
      pop: () => popView(isKeyboardNav),
      close: () => setIsOpen(false),
    }),
    [viewRegistry, isKeyboardNav, stack.length, enterView, popView, setIsOpen]
  );
  // Runs a row's handler and reports whether it moved the stack.
  const runHandler = useCallback((handler: () => void) => {
    movedRef.current = false;
    handler();
    const moved = movedRef.current;
    movedRef.current = false;
    return moved;
  }, []);

  const groups = useMemo(() => normalizeItems(items), [items]);
  const allRows = useMemo(() => flattenGroups(groups), [groups]);
  const allOptions = useMemo(() => allRows.filter(isOption), [allRows]);

  const visibleGroups = useMemo(() => {
    const filtered = filterGroups(groups, filterText);
    if (searching && otherOptionsTitle !== undefined) {
      const visible = new Set(flattenGroups(filtered).map(rowKey));
      const unmatched = allRows.filter((row) => !visible.has(rowKey(row)));
      if (unmatched.length > 0) {
        return [
          ...filtered,
          { key: "other", title: otherOptionsTitle, rows: unmatched },
        ];
      }
    }
    return filtered;
  }, [groups, filterText, searching, otherOptionsTitle, allRows]);

  // The selection: a picked option, or a toggle that is on. Both keep a
  // foldable group open when the list opens.
  const isSelected = useCallback(
    (row: DropdownRow) => {
      if (row.kind === "option") {
        return values ? values.has(row.value) : row.value === value;
      }
      return row.kind === "toggle" && row.checked;
    },
    [values, value]
  );
  const { foldedGroups, toggleGroup } = useFoldedGroups({
    isOpen,
    groups: visibleGroups,
    isSelected,
    searching,
    viewKey: currentViewKey,
  });
  const shownOptions = useMemo(
    () =>
      foldedGroups
        .filter((group) => !group.folded)
        .flatMap((group) => group.rows)
        .filter(isOption),
    [foldedGroups]
  );

  const navItems = useMemo(
    () => buildNavItems(foldedGroups, create?.text),
    [foldedGroups, create?.text]
  );
  const navIds = useMemo(
    () => navItems.map((item) => navItemElementId(id, item)),
    [id, navItems]
  );
  const navSignature = navIds.join("\n");

  // A view change lands the keyboard on the view's first row, or back on
  // the row that pushed it; the pointer on nothing.
  const { pending } = highlight;
  const highlightedIndex =
    pending === null
      ? highlight.index
      : pending.kind === "none"
        ? -1
        : pending.kind === "first"
          ? navItems.findIndex(
              (item) => item.kind !== "row" || !item.row.disabled
            )
          : navIds.indexOf(pending.id);

  // The stops changed under a highlight the caller did not move (a type-in
  // filtered the rows): follow the highlighted stop to its new index, or
  // clear the highlight when it filtered out. A highlight the caller moved
  // in the same render (typing resets it to the first row) is theirs.
  const [lastNav, setLastNav] = useState({
    ids: navIds,
    signature: navSignature,
    index: highlightedIndex,
  });
  if (
    lastNav.signature !== navSignature ||
    lastNav.index !== highlightedIndex
  ) {
    let index = highlightedIndex;
    if (
      pending === null &&
      lastNav.signature !== navSignature &&
      lastNav.index === highlightedIndex &&
      highlightedIndex >= 0
    ) {
      index = navIds.indexOf(lastNav.ids[highlightedIndex]);
    }
    setLastNav({ ids: navIds, signature: navSignature, index });
    if (index !== highlightedIndex) setHighlight({ index, pending: null });
  }

  // A type-in combobox highlights the option its text matches exactly; the
  // keyboard, once it drives, keeps its own stop.
  if (highlightExactQuery && !isKeyboardNav && isOpen && searching) {
    const index = navItems.findIndex(
      (item) =>
        item.kind === "row" &&
        item.row.kind === "option" &&
        optionMatchesExactly(item.row, filterText)
    );
    if (index >= 0 && index !== highlightedIndex)
      setHighlight({ index, pending: null });
  }

  // What Enter, or a click, does to a stop. An action or a custom row
  // closes the list unless it asked to stay, leads to a view or moved the
  // stack; a toggle and a multi pick keep it open for the next one.
  const onCreate = create?.onCreate;
  const activateRow = useCallback(
    (row: DropdownRow) => {
      if (row.disabled) return;
      activatingRef.current = rowElementId(id, row);
      switch (row.kind) {
        case "option": {
          // A link option navigates as an anchor; it is not a pick.
          if (row.href !== undefined) {
            setIsOpen(false);
            break;
          }
          const moved = runHandler(() => onSelect?.(row, views));
          if (closeOnSelect && !moved) setIsOpen(false);
          break;
        }
        case "action": {
          // A link action's row is an anchor: the click itself navigates.
          const moved = runHandler(() => row.onSelect?.(views));
          if (!row.keepOpen && !moved) setIsOpen(false);
          break;
        }
        case "toggle":
          row.onCheckedChange(!row.checked);
          break;
        case "custom": {
          const moved = runHandler(() => row.onActivate?.(views));
          if (!row.keepOpen && !moved) setIsOpen(false);
          break;
        }
      }
    },
    [id, onSelect, views, runHandler, closeOnSelect, setIsOpen]
  );
  const activate = useCallback(
    (item: NavItem) => {
      if (item.kind === "row") {
        const { row } = item;
        if (
          (row.kind === "action" || row.kind === "option") &&
          row.href !== undefined
        ) {
          // Enter clicks the anchor, so the browser navigates as it would
          // for a pointer click; the click handler then runs activateRow.
          document.getElementById(rowElementId(id, row))?.click();
          return;
        }
        activateRow(row);
      } else if (item.kind === "create") onCreate?.(item.text);
      else toggleGroup(item.group);
    },
    [id, activateRow, onCreate, toggleGroup]
  );
  // ArrowRight: a custom row's secondary control.
  const secondary = useCallback(
    (item: NavItem) => {
      if (item.kind !== "row" || item.row.disabled) return false;
      const { row } = item;
      if (row.kind !== "custom" || !row.onSecondary) return false;
      activatingRef.current = rowElementId(id, row);
      row.onSecondary(views);
      return true;
    },
    [id, views]
  );
  // Escape is the keyboard, whatever typing in the search field left the
  // flag at: the highlight returns to the row that led in.
  const back = useCallback(() => {
    if (atRoot) return false;
    setIsKeyboardNav(true);
    popView(true);
    return true;
  }, [atRoot, popView, setIsKeyboardNav]);

  // The keyboard reads the stops through the ref at event time; the
  // trigger reads the highlighted stop's id for aria-activedescendant.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the nav stops and handlers to the ref the keyboard reads at event time
  useLayoutEffect(() => {
    listRef.current = {
      items: navItems,
      activate,
      secondary,
      back,
      highlightedIndex,
      setHighlightedIndex,
      onClose,
    };
  });
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the highlighted row's id to the Dropdown root, whose triggers render aria-activedescendant
  useLayoutEffect(() => {
    setActiveId(
      highlightedIndex >= 0
        ? navItemElementId(id, navItems[highlightedIndex])
        : undefined
    );
  }, [id, navItems, highlightedIndex, setActiveId]);

  // The first exact match reads as selected, like the selection itself.
  const exactValue = useMemo(() => {
    if (exactText === undefined) return undefined;
    return allOptions.find((option) => optionMatchesExactly(option, exactText))
      ?.value;
  }, [allOptions, exactText]);

  const handleGroupToggle = useCallback(
    (group: RowGroup) => toggleGroup(group),
    [toggleGroup]
  );

  // Escape in the search field: inside a view it pops, and focus moves to
  // the field below or the trigger; at the root it closes and the trigger
  // takes focus back, so the field is not left orphaned.
  const below = stack.length > 1 ? stack[stack.length - 2] : undefined;
  const belowHasSearch =
    stack.length > 1
      ? below !== undefined &&
        resolveView(below, viewRegistry).search !== undefined
      : rootSearch !== undefined;

  return (
    <DropdownViewsContext.Provider value={views}>
      <DropdownList
        ref={floatingRef}
        listId={id}
        mode={mode}
        isOpen={isOpen}
        disabled={disabled}
        label={label ?? ""}
        floatingStyles={floatingStyles}
        isPositioned={isPositioned}
        anchoredEdge={anchoredEdge}
        setFloatingRef={setFloatingRef}
        viewKey={currentViewKey}
        viewDirection={viewDirection}
        groups={foldedGroups}
        sizePreset={sizePreset}
        emptySet={allRows.length === 0}
        isSelected={isSelected}
        exactValue={exactValue}
        highlightedIndex={highlightedIndex}
        keyboardNav={isKeyboardNav}
        onActivate={activateRow}
        onToggleGroup={handleGroupToggle}
        create={create}
        maxHeight={maxHeight}
        noMatchText={noMatchText}
        onReachEnd={onReachEnd && (() => onReachEnd(shownOptions))}
        // The pointer took over: the keyboard highlight yields to the row's
        // own hover on whatever the pointer is on.
        onMouseMove={() => {
          if (isKeyboardNav) {
            setIsKeyboardNav(false);
            setHighlightedIndex(-1);
          }
        }}
        // Focus would leave the list from a control inside it: hand the key
        // to the trigger, so Tab walks on and wraps, or closes the list, as
        // it does from the trigger.
        onTabOut={(event) => {
          focusTrigger();
          handleKeyDown(event, {
            typeIn: false,
            typeAhead: false,
            textField: false,
          });
        }}
        searchField={
          search
            ? {
                ...search,
                value: searchText,
                placeholder:
                  search.placeholder || strings.selectSearchPlaceholder,
                onChange: (next) => {
                  setSearchText(next);
                  search.onChange?.(next);
                  // Typing never highlights; only walking the list does.
                  setHighlightedIndex(-1);
                  setIsKeyboardNav(false);
                },
                onKeyDown: (event) => {
                  // The field's letters are the filter, so no type-ahead; Tab
                  // follows the dropdown's setting, else leaves.
                  handleKeyDown(event, {
                    typeIn: false,
                    typeAhead: false,
                    textField: true,
                  });
                  if (event.key === "Escape") {
                    if (stack.length === 0 || !belowHasSearch) focusTrigger();
                  }
                },
              }
            : undefined
        }
      />
    </DropdownViewsContext.Provider>
  );
}

// ---------------------------------------------------------------------------
// Exports
// ---------------------------------------------------------------------------

const DropdownCompound = Object.assign(Dropdown, {
  Anchor: DropdownAnchor,
  Trigger: DropdownTrigger,
  Data: DropdownData,
});

export {
  DropdownCompound as Dropdown,
  type DropdownProps,
  type DropdownAnchorProps,
  type DropdownTriggerElementProps as DropdownTriggerProps,
  type DropdownTriggerBehavior,
  type DropdownDataProps,
  type DropdownTabKey,
  type DropdownVirtualAnchor,
};
