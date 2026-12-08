"use client";

import React, {
  forwardRef,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { cn, prefersReducedMotion } from "@opal/utils";
import { useOpalStrings } from "@opal/strings";
import usePresence from "@opal/hooks/usePresence";
import { ShadowDiv } from "@opal/components/shadow-div/components";
import InputTypeIn from "@opal/components/inputs/texts/input-type-in/components";
import { Divider } from "@opal/components/divider/components";
import { Text } from "@opal/components/text/components";
import { LineItemButton } from "@opal/components/buttons/line-item-button/components";
import { SvgPlus } from "@opal/icons";
import { ModalPortalContext } from "@opal/components/modal/context";
import {
  createElementId,
  groupElementId,
  rowKey,
} from "@opal/components/dropdown/model";
import {
  Row,
  selectsText,
  targetTakesFocus,
} from "@opal/components/dropdown/rows";
import type {
  DropdownMode,
  DropdownRow,
  DropdownSizePreset,
  DropdownSearch,
  RowGroup,
} from "@opal/components/dropdown/types";
import { AncestorDimsBoundary } from "@opal/core/disabled/context";

interface DropdownListProps {
  listId: string;
  mode: DropdownMode;
  isOpen: boolean;
  /** A disabled dropdown's list is closed, even if its `open` is held. */
  disabled: boolean;
  /** The list's accessible name. */
  label: string;
  floatingStyles: React.CSSProperties;
  /**
   * floating-ui has placed and sized the box. Until then the rows lay out
   * at the wrong width, so anything measured against them is off.
   */
  isPositioned: boolean;
  /** The edge the list grows from: a leaving card stays pinned to it. */
  anchoredEdge: "top" | "bottom";
  setFloatingRef: (node: HTMLDivElement | null) => void;
  /** The view on show; a change swaps the rows in place, animated. */
  viewKey: string;
  /** Which way the last view change went: the slide follows it. */
  viewDirection: "forward" | "back";
  /** Post-filter, post-fold groups in render order. */
  groups: RowGroup[];
  sizePreset: DropdownSizePreset;
  /** The supplied set itself is empty, not merely filtered out. */
  emptySet: boolean;
  isSelected: (row: DropdownRow) => boolean;
  /** One more row that reads as selected: the trigger text's exact match. */
  exactValue: string | undefined;
  highlightedIndex: number;
  /**
   * The keyboard drives the highlight. Only then does the list scroll to
   * keep the highlighted row in view; a pointer moving over rows must never
   * scroll the list under itself.
   */
  keyboardNav: boolean;
  onActivate: (row: DropdownRow) => void;
  onToggleGroup: (group: RowGroup) => void;
  /** The pointer moved inside the list: the keyboard highlight yields. */
  onMouseMove: () => void;
  /**
   * Tab from the list's last control, or Shift+Tab from its first: focus
   * would leave the list, so the trigger takes the key instead.
   */
  onTabOut: (event: React.KeyboardEvent<HTMLElement>) => void;
  create?: { text: string; onCreate: (text: string) => void };
  maxHeight?: string;
  noMatchText?: string;
  /** The rows scrolled to within SCROLL_END_THRESHOLD_PX of their end. */
  onReachEnd?: () => void;
  /**
   * A search field pinned above the rows. It takes focus when the list
   * opens; the key handler is the trigger's, so arrows, Enter, Escape and
   * Tab behave the same from either.
   */
  searchField?: Omit<DropdownSearch, "onChange"> & {
    value: string;
    onChange: (value: string) => void;
    onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => void;
  };
}

const SCROLL_END_THRESHOLD_PX = 48;

/** Controls that Tab stops on inside the list. */
const TABBABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]';

/**
 * The list in a portal: the positioned root and, inside it, the card with
 * the search field and the scrolling listbox or menu. The role sits on the
 * scroller, so the search field stays outside the composite while pinned
 * above it. Scrolls the keyboard stop into view, opens around the
 * selection, and swaps the whole card when the view changes.
 */
export const DropdownList = forwardRef<HTMLDivElement, DropdownListProps>(
  (
    {
      listId,
      mode,
      isOpen: isOpenProp,
      disabled,
      label,
      floatingStyles,
      isPositioned,
      anchoredEdge,
      setFloatingRef,
      viewKey,
      viewDirection,
      groups,
      sizePreset,
      emptySet,
      isSelected,
      exactValue,
      highlightedIndex,
      keyboardNav,
      onActivate,
      onToggleGroup,
      onMouseMove,
      onTabOut,
      create,
      maxHeight,
      noMatchText,
      onReachEnd,
      searchField,
    },
    ref
  ) => {
    const strings = useOpalStrings();
    // Inside a modal the list portals into the dialog. From the body, the
    // dialog's focus trap would pull focus back from a pressed row and select
    // the trigger's text.
    const modalPortal = useContext(ModalPortalContext);
    // Disabling closes the list even when a parent holds `open`; it then
    // plays its exit like any close, rather than vanishing mid-animation.
    const isOpen = isOpenProp && !disabled;
    // The list stays mounted one exit animation longer than `isOpen`, so it
    // can animate out without living in the tree while closed.
    const presence = usePresence(isOpen);

    // The search field takes focus when the list opens, so typing starts at
    // once. An effect rather than autoFocus: the field mounts with the list,
    // and focus must follow every open, not only the first mount.
    const searchRef = useRef<HTMLInputElement>(null);
    const hasSearch = searchField !== undefined;
    // What had focus when the pointer pressed in the list; the release
    // gives focus back to it.
    const focusBeforePressRef = useRef<HTMLElement | null>(null);
    // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- focuses the search field on each open and view change
    useEffect(() => {
      // preventScroll: the field can be anywhere before floating-ui places
      // the list, and a focus scroll would move the page behind the portal.
      if (isOpen && hasSearch)
        searchRef.current?.focus({ preventScroll: true });
    }, [isOpen, hasSearch, viewKey]);

    const listRef = useRef<HTMLDivElement | null>(null);

    // A view change swaps the whole card. The old card, re-rendered from
    // the props of the previous commit (inert, under its own ids), is kept
    // one animation longer and slides out; the new card slides in from the
    // other side. Each card keeps its own height throughout.
    const [exiting, setExiting] = useState<{
      key: string;
      props: CardProps;
      width: number | null;
      direction: "forward" | "back";
    } | null>(null);
    // The live card arrived by a view change, from this side. Kept for the
    // card's whole life: it also holds off the box's own entrance on the
    // rows, which would otherwise replay the moment the attribute left.
    const [enter, setEnter] = useState<"forward" | "back" | null>(null);
    // The card and its place as the list closed. The view resets and the
    // trigger may hide underneath the exit, so the list keeps showing this
    // snapshot, where it was, until it unmounts.
    const [frozen, setFrozen] = useState<{
      key: string;
      props: CardProps;
      styles: React.CSSProperties;
      width: number | null;
    } | null>(null);
    const lastCardRef = useRef<{
      key: string;
      props: CardProps;
      styles: React.CSSProperties;
      width: number | null;
    } | null>(null);
    const lastViewKeyRef = useRef(viewKey);
    // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- snapshots the last committed card for the view-swap and close animations, and reads the reduced-motion media query
    useLayoutEffect(() => {
      if (!isOpen) {
        // Closing resets the view underneath the exit: no swap to show,
        // and the next session's first card arrives with the box.
        lastViewKeyRef.current = viewKey;
        setExiting(null);
        setEnter(null);
        setFrozen(lastCardRef.current);
        return;
      }
      setFrozen(null);
      if (lastViewKeyRef.current === viewKey) return;
      lastViewKeyRef.current = viewKey;
      setEnter(viewDirection);
      // Reduced motion swaps at once: no old card to animate away, and no
      // exit animation whose end would clear it.
      const last = lastCardRef.current;
      if (last && last.key !== viewKey && !prefersReducedMotion()) {
        setExiting({ ...last, direction: viewDirection });
      }
    }, [isOpen, viewKey, viewDirection]);

    // Keyboard navigation keeps the highlighted row in view. Pointer
    // highlights never scroll: the list must not move under the mouse.
    // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the list DOM to keep the keyboard-highlighted row in view
    useEffect(() => {
      if (!isOpen || !keyboardNav || highlightedIndex < 0) return;
      scrollWithinList(
        liveCard(listRef.current)?.querySelector(
          `[data-index="${highlightedIndex}"]`
        ),
        "nearest"
      );
    }, [highlightedIndex, isOpen, keyboardNav]);

    // Opening shows the selection: the (first) selected row is centred in
    // view, so a long list opens around the current value. Waits for
    // floating-ui to size the box: before that the rows lay out single-line
    // at the wrong width, the centre is computed on those heights, and the
    // selection lands below the fold once the descriptions wrap.
    // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls the list DOM to centre the selected row once floating-ui has positioned it
    useEffect(() => {
      if (!isOpen || !isPositioned) return;
      const selected = liveCard(listRef.current)?.querySelector(
        '[role="option"][aria-selected="true"]'
      );
      scrollWithinList(selected, "center");
    }, [isOpen, isPositioned]);

    const cardProps: CardProps = {
      listId,
      mode,
      label,
      groups,
      sizePreset,
      emptySet,
      isSelected,
      exactValue,
      highlightedIndex,
      onActivate,
      onToggleGroup,
      create,
      maxHeight,
      noMatchText,
      onReachEnd,
      searchField,
    };
    // What this commit shows, for the next view change to animate away.
    // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records this commit's card and its measured DOM width for the next view swap
    useLayoutEffect(() => {
      if (!isOpen) return;
      lastCardRef.current = {
        key: viewKey,
        props: cardProps,
        styles: floatingStyles,
        width: liveCard(listRef.current)?.offsetWidth ?? null,
      };
    });

    if (!presence.mounted || typeof document === "undefined") {
      return null;
    }

    return createPortal(
      <AncestorDimsBoundary>
        <div
          ref={(node) => {
            listRef.current = node;
            setFloatingRef(node);
            if (typeof ref === "function") ref(node);
            else if (ref) ref.current = node;
          }}
          // The root: positioned, animated and dismissed as one. The listbox
          // or menu role is on the scroller inside the card, so the search
          // field is not a child of the composite.
          role="presentation"
          // Closed while exiting: invisible to AT and to the pointer.
          aria-hidden={presence.state === "closed" || undefined}
          data-state={presence.state}
          // Highlighting is modal: while the keyboard drives it, rows and
          // titles ignore the pointer so no hover paints beside the keyboard
          // stop. The first pointer movement hands control back.
          data-keyboard-nav={keyboardNav || undefined}
          onMouseMove={onMouseMove}
          className="opal-dropdown"
          style={frozen?.styles ?? floatingStyles}
          onAnimationEnd={presence.onAnimationEnd}
          // A press keeps its default, so text in the list can be selected.
          // Focus then goes back where it was (the trigger or the search
          // field), so a pick never blurs it, unless the press selected text
          // or went to a control that needs focus.
          onMouseDown={() => {
            const active = document.activeElement;
            focusBeforePressRef.current =
              active instanceof HTMLElement ? active : null;
          }}
          onMouseUp={(e) => {
            const before = focusBeforePressRef.current;
            focusBeforePressRef.current = null;
            if (!before || targetTakesFocus(e) || selectsText()) return;
            if (document.activeElement !== before) {
              before.focus({ preventScroll: true });
            }
          }}
          onKeyDown={(e) => {
            if (e.key === "Tab" && !e.defaultPrevented) {
              const controls = Array.from(
                e.currentTarget.querySelectorAll<HTMLElement>(TABBABLE)
              );
              const edge = e.shiftKey ? controls[0] : controls.at(-1);
              if (e.target === edge) onTabOut(e);
            }
            // Keys typed into the list (its search field, a control in a
            // custom row) are the list's. React bubbles them through the
            // portal to the trigger's ancestors, where a row's drag handle or
            // link would otherwise claim Space and Enter.
            e.stopPropagation();
          }}
          onWheel={(e) => {
            // Scroll here, not in whatever sits behind the portal.
            e.stopPropagation();
          }}
          onTouchMove={(e) => {
            e.stopPropagation();
          }}
        >
          <div className="opal-dropdown-stage">
            {/* Keyed by view, so a change mounts a new card and plays its
              entrance. The first card of a session does not slide: the
              root's own entrance covers it. */}
            <Card
              key={frozen?.key ?? viewKey}
              live
              searchRef={searchRef}
              data-enter={enter ?? undefined}
              {...(frozen?.props ?? cardProps)}
            />
            {exiting && (
              // The card that just left, rendered after the live one so an
              // id lookup or a query finds the live card first.
              <Card
                key={`exit-${exiting.key}`}
                live={false}
                data-exit={exiting.direction}
                data-pin={anchoredEdge}
                // Its own width, should the new view ask for another.
                style={
                  exiting.width === null ? undefined : { width: exiting.width }
                }
                onExit={() => setExiting(null)}
                {...exiting.props}
                listId={`${listId}-exit`}
                onReachEnd={undefined}
              />
            )}
          </div>
        </div>
      </AncestorDimsBoundary>,
      modalPortal ?? document.body
    );
  }
);

DropdownList.displayName = "DropdownList";

// ---------------------------------------------------------------------------
// Card
// ---------------------------------------------------------------------------

/** The first card in the root: the one on show, before any that is leaving. */
function liveCard(root: HTMLElement | null): HTMLElement | null {
  return root?.querySelector<HTMLElement>(".opal-dropdown-card") ?? null;
}

/**
 * Scrolls a row into view inside the list's own scroller only.
 * `scrollIntoView` also scrolls every ancestor of the portal, `<body>`
 * included even under `overflow: hidden`, which moves the whole page.
 * Like `scrollIntoView`, "nearest" keeps the row's `scroll-margin-block`
 * clear of the edge, so a stop never parks under the mask fade.
 */
export function scrollWithinList(
  row: Element | null | undefined,
  block: "nearest" | "center"
): void {
  const scroller: HTMLElement | null | undefined = row?.closest<HTMLElement>(
    ".opal-dropdown-scroll"
  );
  if (!row || !scroller) return;
  const rowRect: DOMRect = row.getBoundingClientRect();
  const viewTop: number =
    scroller.getBoundingClientRect().top + scroller.clientTop;
  const viewBottom: number = viewTop + scroller.clientHeight;
  // The row's top in the scroller's content coordinates.
  const rowTop: number = rowRect.top - viewTop + scroller.scrollTop;
  if (block === "center") {
    scroller.scrollTop = rowTop - (scroller.clientHeight - rowRect.height) / 2;
    return;
  }
  const style: CSSStyleDeclaration = window.getComputedStyle(row);
  const marginStart: number =
    Number.parseFloat(style.scrollMarginBlockStart) || 0;
  const marginEnd: number = Number.parseFloat(style.scrollMarginBlockEnd) || 0;
  if (rowRect.top - marginStart < viewTop) {
    scroller.scrollTop = rowTop - marginStart;
  } else if (rowRect.bottom + marginEnd > viewBottom) {
    scroller.scrollTop =
      rowTop + rowRect.height + marginEnd - scroller.clientHeight;
  }
}

/** What a card renders: the search field and the rows of one view. */
interface CardProps {
  listId: string;
  mode: DropdownMode;
  label: string;
  groups: RowGroup[];
  sizePreset: DropdownSizePreset;
  emptySet: boolean;
  isSelected: (row: DropdownRow) => boolean;
  exactValue: string | undefined;
  highlightedIndex: number;
  onActivate: (row: DropdownRow) => void;
  onToggleGroup: (group: RowGroup) => void;
  create?: { text: string; onCreate: (text: string) => void };
  maxHeight?: string;
  noMatchText?: string;
  onReachEnd?: () => void;
  searchField?: DropdownListProps["searchField"];
}

interface CardElementProps extends CardProps {
  /**
   * The card on show. A card that is leaving is inert and hidden from AT,
   * and renders under its own ids so nothing on it collides with the live
   * card.
   */
  live: boolean;
  searchRef?: React.RefObject<HTMLInputElement | null>;
  "data-enter"?: "forward" | "back";
  "data-exit"?: "forward" | "back";
  /** Which stage edge a leaving card stays on while the live one resizes. */
  "data-pin"?: "top" | "bottom";
  style?: React.CSSProperties;
  /** The leaving card's own exit animation ended. */
  onExit?: () => void;
}

/**
 * The bordered box: a pinned search field, then the scrolling listbox or
 * menu with its groups, dividers, create row and rows.
 */
function Card({
  live,
  searchRef,
  "data-enter": enter,
  "data-exit": exit,
  "data-pin": pin,
  style,
  onExit,
  listId,
  mode,
  label,
  groups,
  sizePreset,
  emptySet,
  isSelected,
  exactValue,
  highlightedIndex,
  onActivate,
  onToggleGroup,
  create,
  maxHeight,
  noMatchText,
  onReachEnd,
  searchField,
}: CardElementProps) {
  const strings = useOpalStrings();
  const hasSearch = searchField !== undefined;
  // The list owns the field's text and keys; the rest is the caller's.
  const {
    value = "",
    placeholder = "",
    onChange = () => {},
    onKeyDown,
    ...fieldProps
  } = searchField ?? {};
  const totalRows = groups.reduce(
    (count, group) => count + group.rows.length,
    0
  );

  return (
    <div
      className="opal-dropdown-card"
      data-enter={enter}
      data-exit={exit}
      data-pin={pin}
      style={style}
      inert={!live || undefined}
      aria-hidden={!live || undefined}
      onAnimationEnd={(e) => {
        // The card's own exit, not a child's animation bubbling up.
        if (e.target === e.currentTarget) onExit?.();
      }}
    >
      {searchField && (
        <div
          role="presentation"
          className="opal-dropdown-search"
          // The list root gives focus back after a press; a press into the
          // search field must keep focus there. The click is held too:
          // React bubbles through the portal, and a trigger root's click
          // would pull focus straight back.
          onMouseDown={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          <InputTypeIn
            {...fieldProps}
            ref={searchRef}
            icon="search"
            variant="internal"
            placeholder={placeholder}
            aria-label={placeholder}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={onKeyDown}
          />
        </div>
      )}
      <ShadowDiv
        shadowHeight={3}
        // Rows fade out at the edges: a painted shadow sat on top of them
        // and read as a smudge on the light surface. With a search field
        // the top is different: the field casts a shadow on rows scrolled
        // under it.
        variant={hasSearch ? { top: "shadow", bottom: "mask" } : "mask"}
        // The rise-and-settle runs on this non-scrolling wrapper: a
        // transform on the scroller itself makes Chromium repaint it at
        // scroll offset 0 for a frame when compositing switches.
        containerClassName="opal-dropdown-content"
        className={cn("opal-dropdown-scroll", !maxHeight && "max-h-60")}
        // The composite: what the trigger controls and the rows belong to.
        id={`${listId}-listbox`}
        role={mode === "picker" ? "listbox" : "menu"}
        aria-label={label}
        tabIndex={-1}
        // The search field brings its own 4px below; the rows start right
        // under that, with no inset of their own.
        data-under-search={hasSearch || undefined}
        style={{
          // Scroll independently of whatever sits behind the portal.
          overscrollBehavior: "contain",
          maxHeight: maxHeight || undefined,
        }}
        onScroll={(e) => {
          const el = e.currentTarget;
          const remaining = el.scrollHeight - el.scrollTop - el.clientHeight;
          if (remaining <= SCROLL_END_THRESHOLD_PX) onReachEnd?.();
        }}
      >
        {totalRows === 0 && !create ? (
          // An empty SET gets the icon'd empty state; a filter that
          // matched nothing keeps the lightweight text row.
          emptySet ? (
            <div className="opal-dropdown-empty-set">
              <Text as="p" color="text-03" font="secondary-body">
                {strings.selectEmptySet}
              </Text>
            </div>
          ) : (
            <div className="opal-dropdown-no-match">
              {noMatchText ?? strings.comboBoxNoOptions}
            </div>
          )
        ) : (
          <Rows
            listId={listId}
            mode={mode}
            groups={groups}
            sizePreset={sizePreset}
            isSelected={isSelected}
            exactValue={exactValue}
            highlightedIndex={highlightedIndex}
            onActivate={onActivate}
            onToggleGroup={onToggleGroup}
            create={create}
          />
        )}
      </ShadowDiv>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Rows
// ---------------------------------------------------------------------------

interface RowsProps {
  listId: string;
  mode: DropdownMode;
  groups: RowGroup[];
  sizePreset: DropdownSizePreset;
  isSelected: (row: DropdownRow) => boolean;
  exactValue: string | undefined;
  highlightedIndex: number;
  onActivate: (row: DropdownRow) => void;
  onToggleGroup: (group: RowGroup) => void;
  create?: { text: string; onCreate: (text: string) => void };
}

/**
 * The grouped rows: a titled Divider above each titled group, plain rows
 * for loose rows, and the create row pinned first. The stops are numbered
 * in render order, the same order the keyboard walks.
 */
function Rows({
  listId,
  mode,
  groups,
  sizePreset,
  isSelected,
  exactValue,
  highlightedIndex,
  onActivate,
  onToggleGroup,
  create,
}: RowsProps) {
  const strings = useOpalStrings();
  let index = create ? 1 : 0;

  return (
    <>
      {create && (
        <LineItemButton
          presentational
          selectVariant="select-heavy"
          interaction={highlightedIndex === 0 ? "hover" : "rest"}
          rounding={2}
          title={create.text}
          font={sizePreset === "secondary" ? "secondary-body" : "main-ui-body"}
          padding={sizePreset === "secondary" ? 0 : 0.5}
          rightChildren={<SvgPlus className="opal-dropdown-create-icon" />}
          id={createElementId(listId)}
          data-index={0}
          role={mode === "picker" ? "option" : "menuitem"}
          tabIndex={-1}
          {...(mode === "picker" && { "aria-selected": false })}
          aria-label={strings.comboBoxCreateOption(
            strings.comboBoxCreate,
            create.text
          )}
          onClick={(e) => {
            e.stopPropagation();
            create.onCreate(create.text);
          }}
        />
      )}

      {/* A line separates consecutive groups; it carries the group's title
          when it has one. A titled first group keeps its title line. */}
      {groups.map((group, groupIndex) => {
        const isFoldable = group.foldable && group.title !== undefined;
        // The title claims its stop before the rows claim theirs.
        const headerIndex = isFoldable ? index++ : -1;
        // A folded group's rows stay mounted for the fold animation but
        // hold no keyboard stop: no index, no highlight.
        const rows = group.rows.map((row) => {
          const rowIndex = group.folded ? -1 : index++;
          return (
            <Row
              key={rowKey(row)}
              listId={listId}
              mode={mode}
              row={row}
              sizePreset={sizePreset}
              index={rowIndex}
              isHighlighted={rowIndex >= 0 && rowIndex === highlightedIndex}
              isSelected={
                isSelected(row) ||
                (!group.folded &&
                  row.kind === "option" &&
                  row.value === exactValue)
              }
              onActivate={onActivate}
            />
          );
        });
        // A foldable group's title is its fold control and a keyboard stop
        // of its own; its rows are its children, withheld while folded. The
        // group names itself by the title; the header is the stop, with the
        // id aria-activedescendant points at and its folded state.
        if (isFoldable && group.title !== undefined) {
          return (
            <div
              key={group.key}
              role="group"
              aria-label={group.title}
              className="opal-dropdown-group opal-dropdown-titled"
            >
              <Divider
                title={group.title}
                foldable
                open={!group.folded}
                onOpenChange={() => onToggleGroup(group)}
                // Only the keyboard stop reads as hover; an open title stays
                // at rest, unlike a standalone foldable Divider.
                interaction={
                  headerIndex === highlightedIndex ? "hover" : "rest"
                }
                // In a picker the title is a button, not an option: it is
                // never picked, and the rows stay the only options.
                headerProps={{
                  id: groupElementId(listId, group.key),
                  "data-index": headerIndex,
                  role: mode === "picker" ? "button" : "menuitem",
                  "aria-expanded": !group.folded,
                  tabIndex: -1,
                }}
              >
                <div className="opal-dropdown-group-rows">{rows}</div>
              </Divider>
            </div>
          );
        }
        return (
          <React.Fragment key={group.key}>
            {group.title !== undefined ? (
              <div className="opal-dropdown-titled">
                <Divider title={group.title} />
              </div>
            ) : (
              groupIndex > 0 && <Divider />
            )}
            {rows}
          </React.Fragment>
        );
      })}
    </>
  );
}
