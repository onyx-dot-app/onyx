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
    const modalPortal = useContext(ModalPortalContext);
    const isOpen = isOpenProp && !disabled;
    const presence = usePresence(isOpen);

    // The search field takes focus when the list opens, so typing starts at
    // once. An effect rather than autoFocus: the field mounts with the list,
    // and focus must follow every open, not only the first mount.
    const searchRef = useRef<HTMLInputElement>(null);
    const hasSearch = searchField !== undefined;
    const focusBeforePressRef = useRef<HTMLElement | null>(null);
    useEffect(() => {
      if (isOpen && hasSearch)
        searchRef.current?.focus({ preventScroll: true });
    }, [isOpen, hasSearch, viewKey]);

    const listRef = useRef<HTMLDivElement | null>(null);

    const [exiting, setExiting] = useState<{
      key: string;
      props: CardProps;
      width: number | null;
      direction: "forward" | "back";
    } | null>(null);
    const [enter, setEnter] = useState<"forward" | "back" | null>(null);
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
    useLayoutEffect(() => {
      if (!isOpen) {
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
      const last = lastCardRef.current;
      if (last && last.key !== viewKey && !prefersReducedMotion()) {
        setExiting({ ...last, direction: viewDirection });
      }
    }, [isOpen, viewKey, viewDirection]);

    // Keyboard navigation keeps the highlighted row in view. Pointer
    // highlights never scroll: the list must not move under the mouse.
    useEffect(() => {
      if (!isOpen || !keyboardNav || highlightedIndex < 0) return;
      scrollWithinList(
        liveCard(listRef.current)?.querySelector(
          `[data-index="${highlightedIndex}"]`
        ),
        "nearest"
      );
    }, [highlightedIndex, isOpen, keyboardNav]);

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
          role="presentation"
          aria-hidden={presence.state === "closed" || undefined}
          data-state={presence.state}
          data-keyboard-nav={keyboardNav || undefined}
          onMouseMove={onMouseMove}
          className="opal-dropdown"
          style={frozen?.styles ?? floatingStyles}
          onAnimationEnd={presence.onAnimationEnd}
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
            e.stopPropagation();
          }}
          onWheel={(e) => {
            e.stopPropagation();
          }}
          onTouchMove={(e) => {
            e.stopPropagation();
          }}
        >
          <div className="opal-dropdown-stage">
            <Card
              key={frozen?.key ?? viewKey}
              live
              searchRef={searchRef}
              data-enter={enter ?? undefined}
              {...(frozen?.props ?? cardProps)}
            />
            {exiting && (
              <Card
                key={`exit-${exiting.key}`}
                live={false}
                data-exit={exiting.direction}
                data-pin={anchoredEdge}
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
        variant={hasSearch ? { top: "shadow", bottom: "mask" } : "mask"}
        containerClassName="opal-dropdown-content"
        className={cn("opal-dropdown-scroll", !maxHeight && "max-h-60")}
        id={`${listId}-listbox`}
        role={mode === "picker" ? "listbox" : "menu"}
        aria-label={label}
        tabIndex={-1}
        data-under-search={hasSearch || undefined}
        style={{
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

      {groups.map((group, groupIndex) => {
        const isFoldable = group.foldable && group.title !== undefined;
        const headerIndex = isFoldable ? index++ : -1;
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
                interaction={
                  headerIndex === highlightedIndex ? "hover" : "rest"
                }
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
