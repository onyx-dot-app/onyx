"use client";

import { Section } from "@opal/layouts";
import React, {
  createContext,
  useContext,
  useEffect,
  useCallback,
  useEffectEvent,
} from "react";
import { useFocusOnMount } from "@opal/hooks";
import { useTranslations } from "next-intl";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import * as VisuallyHidden from "@radix-ui/react-visually-hidden";
import useContainerCenter from "@/hooks/useContainerCenter";
import { cn } from "@opal/utils";
import { Text, InputTypeIn, Divider } from "@opal/components";
import LineItem from "@/refresh-components/buttons/LineItem";
import Tag from "@/refresh-components/buttons/Tag";
import { Button } from "@opal/components";
import ScrollIndicatorDiv from "@/refresh-components/ScrollIndicatorDiv";
import { SvgSearch, SvgX } from "@opal/icons";
import type {
  CommandMenuProps,
  CommandMenuContentProps,
  CommandMenuHeaderProps,
  CommandMenuListProps,
  CommandMenuFilterProps,
  CommandMenuItemProps,
  CommandMenuActionProps,
  CommandMenuFooterProps,
  CommandMenuFooterActionProps,
  CommandMenuContextValue,
} from "./types";

// =============================================================================
// Context
// =============================================================================

const CommandMenuContext = createContext<CommandMenuContextValue | null>(null);

function useCommandMenuContext() {
  const context = useContext(CommandMenuContext);
  if (!context) {
    throw new Error(
      "CommandMenu compound components must be used within CommandMenu"
    );
  }
  return context;
}

// =============================================================================
// CommandMenu Root
// =============================================================================

/**
 * Gets ordered items by querying DOM for data-command-item elements.
 * Safe to call in event handlers (after DOM is committed).
 */
function getOrderedItems(container: HTMLElement | null) {
  return Array.from(
    container?.querySelectorAll<HTMLElement>("[data-command-item]") ?? []
  );
}

function defaultRow(rows: HTMLElement[]) {
  return (
    rows.find((row) => row.dataset.defaultHighlight !== "false") ?? rows[0]
  );
}

type Highlight = { value: string; type: "filter" | "item" | "action" };

function getHighlight(row: HTMLElement | undefined): Highlight | null {
  const value = row?.dataset.commandItem;
  const type = row?.dataset.commandType;
  return value !== undefined &&
    (type === "item" || type === "filter" || type === "action")
    ? { value, type }
    : null;
}

/**
 * CommandMenu Root Component
 *
 * Wrapper around Radix Dialog.Root for managing command menu state.
 * Centralizes all keyboard/selection logic - items only render and report mouse events.
 *
 * @example
 * ```tsx
 * <CommandMenu open={isOpen} onOpenChange={setIsOpen}>
 *   <CommandMenu.Content>
 *     <CommandMenu.Header placeholder="Search..." />
 *     <CommandMenu.List>
 *       <CommandMenu.Item value="1">Item 1</CommandMenu.Item>
 *     </CommandMenu.List>
 *     <CommandMenu.Footer />
 *   </CommandMenu.Content>
 * </CommandMenu>
 * ```
 */
function CommandMenuRoot({ open, onOpenChange, children }: CommandMenuProps) {
  const [highlight, setHighlight] = React.useState<Highlight | null>(null);
  const highlightedValue = highlight?.value ?? null;
  const highlightedItemType = highlight?.type ?? null;
  const [isKeyboardNav, setIsKeyboardNav] = React.useState(false);
  const [list, setList] = React.useState<HTMLDivElement | null>(null);
  const [wasOpen, setWasOpen] = React.useState(open);
  if (wasOpen !== open) {
    setWasOpen(open);
    if (!open) {
      setHighlight(null);
      setIsKeyboardNav(false);
    }
  }

  const refreshHighlight = useEffectEvent(() => {
    const rows = getOrderedItems(list);
    const current = rows.find(
      (row) => row.dataset.commandItem === highlightedValue
    );
    const next = getHighlight(
      current && current.dataset.defaultHighlight !== "false"
        ? current
        : defaultRow(rows)
    );
    if (next?.value !== highlight?.value || next?.type !== highlight?.type)
      setHighlight(next);
  });

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- observes selectable rows as search results mount, move, or change type
  useEffect(() => {
    if (!open || !list) return;
    refreshHighlight();
    const observer = new MutationObserver((records) => {
      const touchesRow = (node: Node) =>
        node instanceof Element &&
        (node.matches("[data-command-item]") ||
          !!node.querySelector("[data-command-item]"));
      if (
        records.some(
          (record) =>
            record.type === "attributes" ||
            [...record.addedNodes, ...record.removedNodes].some(touchesRow)
        )
      )
        refreshHighlight();
    });
    observer.observe(list, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: [
        "data-command-item",
        "data-command-type",
        "data-default-highlight",
      ],
    });
    return () => observer.disconnect();
  }, [list, open]);

  const onItemMouseEnter = (row: HTMLElement) => {
    if (!isKeyboardNav) setHighlight(getHighlight(row));
  };

  const onItemMouseMove = (row: HTMLElement) => {
    setIsKeyboardNav(false);
    if (row.dataset.commandItem !== highlightedValue)
      setHighlight(getHighlight(row));
  };

  const closeMenu = () => onOpenChange(false);

  const onListMouseLeave = () => {
    if (!isKeyboardNav)
      setHighlight(getHighlight(defaultRow(getOrderedItems(list))));
  };

  function scrollItemIntoView(el: HTMLElement) {
    const container = el.closest("[data-command-menu-list]");
    if (container) {
      const containerRect = container.getBoundingClientRect();
      const elRect = el.getBoundingClientRect();

      const scrollMargin = 60;
      if (elRect.top < containerRect.top + scrollMargin) {
        container.scrollTop -= containerRect.top + scrollMargin - elRect.top;
      } else if (elRect.bottom > containerRect.bottom) {
        container.scrollTop += elRect.bottom - containerRect.bottom;
      }
    }
  }

  // Keyboard handler - centralized for all keys including Enter
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      switch (e.key) {
        case "ArrowDown": {
          e.preventDefault();
          setIsKeyboardNav(true);
          const items = getOrderedItems(list);
          if (items.length === 0) return;

          const currentIndex = highlightedValue
            ? items.findIndex(
                (row) => row.dataset.commandItem === highlightedValue
              )
            : -1;
          const nextIndex =
            currentIndex < items.length - 1 ? currentIndex + 1 : 0;
          const nextItem = items[nextIndex];
          if (nextItem !== undefined) {
            setHighlight(getHighlight(nextItem));
            scrollItemIntoView(nextItem);
          }
          break;
        }
        case "ArrowUp": {
          e.preventDefault();
          setIsKeyboardNav(true);
          const items = getOrderedItems(list);
          if (items.length === 0) return;

          const currentIndex = highlightedValue
            ? items.findIndex(
                (row) => row.dataset.commandItem === highlightedValue
              )
            : 0;
          const prevIndex =
            currentIndex > 0 ? currentIndex - 1 : items.length - 1;
          const prevItem = items[prevIndex];
          if (prevItem !== undefined) {
            setHighlight(getHighlight(prevItem));
            scrollItemIntoView(prevItem);
          }
          break;
        }
        case "Enter": {
          // A focused filter header already handled its own Enter. The search
          // input also prevents Enter, so match on the item, not the flag.
          if (
            e.defaultPrevented &&
            e.target instanceof Element &&
            e.target.closest("[data-command-item]")
          ) {
            break;
          }
          e.preventDefault();
          e.stopPropagation();
          if (highlightedValue) {
            const row = getOrderedItems(list).find(
              (row) => row.dataset.commandItem === highlightedValue
            );
            row?.querySelector<HTMLElement>('[role="button"],button')?.click();
          }
          break;
        }
        case "Escape": {
          e.preventDefault();
          onOpenChange(false);
          break;
        }
      }
    },
    [highlightedValue, onOpenChange, list]
  );

  const contextValue: CommandMenuContextValue = {
    highlightedValue,
    highlightedItemType,
    isKeyboardNav,
    setList,
    onItemMouseEnter,
    onItemMouseMove,
    closeMenu,
    onListMouseLeave,
    handleKeyDown,
  };

  return (
    <CommandMenuContext.Provider value={contextValue}>
      <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
        {children}
      </DialogPrimitive.Root>
    </CommandMenuContext.Provider>
  );
}

// =============================================================================
// CommandMenu Content
// =============================================================================

/**
 * CommandMenu Content Component
 *
 * Modal container with overlay, sizing, and animations.
 * Keyboard handling is centralized in Root and accessed via context.
 */
const CommandMenuContent = React.forwardRef<
  React.ComponentRef<typeof DialogPrimitive.Content>,
  CommandMenuContentProps
>(function CommandMenuContent({ children, onCloseAutoFocus }, ref) {
  const t = useTranslations("common.commandMenu");
  const { handleKeyDown } = useCommandMenuContext();
  const { centerX, hasContainerCenter } = useContainerCenter();

  return (
    <DialogPrimitive.Portal>
      {/* Overlay - fixed to full viewport, hidden from assistive technology */}
      <DialogPrimitive.Overlay
        aria-hidden="true"
        className={cn(
          "fixed inset-0 z-modal-overlay bg-mask-03 backdrop-blur-03 pointer-events-none",
          "data-[state=open]:animate-in data-[state=closed]:animate-out",
          "data-[state=open]:fade-in-0 data-[state=closed]:fade-out-0"
        )}
      />
      {/* Content - positioned and animated like every Opal modal: top-aligned,
          centred on the main container when available, else the viewport */}
      <DialogPrimitive.Content
        ref={ref}
        onKeyDown={handleKeyDown}
        onCloseAutoFocus={onCloseAutoFocus}
        style={
          hasContainerCenter && centerX !== null ? { left: centerX } : undefined
        }
        {...(!hasContainerCenter && { "data-viewport-centered": "" })}
        className={cn(
          "opal-modal-positioner",
          "bg-background-tint-00 border rounded-16 shadow-2xl outline-hidden",
          "flex flex-col overflow-hidden",
          "w-128",
          "min-h-60"
        )}
      >
        <VisuallyHidden.Root asChild>
          <DialogPrimitive.Title>{t("dialog.title")}</DialogPrimitive.Title>
        </VisuallyHidden.Root>
        {children}
      </DialogPrimitive.Content>
    </DialogPrimitive.Portal>
  );
});
CommandMenuContent.displayName = "CommandMenuContent";

// =============================================================================
// CommandMenu Header
// =============================================================================

/**
 * CommandMenu Header Component
 *
 * Contains filter tags and search input.
 * Arrow keys preventDefault at input level (to stop cursor movement) then bubble to Content.
 */
function CommandMenuHeader({
  placeholder,
  filters = [],
  value = "",
  onValueChange,
  onFilterRemove,
  onClose,
  onEmptyBackspace,
}: CommandMenuHeaderProps) {
  const t = useTranslations("common.commandMenu");
  const focusOnMount = useFocusOnMount<HTMLInputElement>();

  // Prevent default for arrow/enter keys so they don't move cursor or submit forms
  // The actual handling happens in Root's centralized handler via event bubbling
  const handleInputKeyDown = useCallback(
    (e: React.KeyboardEvent<HTMLInputElement>) => {
      if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Enter") {
        e.preventDefault();
      }
      // Handle backspace on empty input for navigation
      if (e.key === "Backspace" && !value) {
        onEmptyBackspace?.();
      }
    },
    [value, onEmptyBackspace]
  );

  return (
    <div className="shrink-0">
      {/* Top row: Search icon, filters, close button */}
      <div className="px-3 pt-3 flex flex-row justify-between items-center">
        <Section flexDirection="row" justifyContent="start" gap={2} width="fit">
          {/* Standalone search icon */}
          <SvgSearch className="w-6 h-6 stroke-text-04" />
          {filters.map((filter) => (
            <Tag
              variant="editable"
              key={filter.id}
              label={filter.label}
              icon={filter.icon}
              onRemove={
                onFilterRemove ? () => onFilterRemove(filter.id) : undefined
              }
            />
          ))}
        </Section>
        {onClose && (
          <DialogPrimitive.Close asChild>
            <Button
              icon={SvgX}
              prominence="tertiary"
              size="sm"
              onClick={onClose}
              aria-label={t("closeButton.ariaLabel")}
            />
          </DialogPrimitive.Close>
        )}
      </div>
      {/* Search input - arrow/enter keys bubble up to Content for centralized handling */}
      <div className="px-2 pb-2 pt-0.5">
        <InputTypeIn
          variant="internal"
          placeholder={placeholder ?? t("search.placeholder")}
          value={value}
          onChange={(e) => onValueChange?.(e.target.value)}
          onKeyDown={handleInputKeyDown}
          ref={focusOnMount}
        />
      </div>
    </div>
  );
}

// =============================================================================
// CommandMenu List
// =============================================================================

/**
 * CommandMenu List Component
 *
 * Scrollable container for menu items with scroll shadow indicators.
 * Uses ScrollIndicatorDiv for automatic scroll shadows.
 */
function CommandMenuList({ children, emptyMessage }: CommandMenuListProps) {
  const t = useTranslations("common.commandMenu");
  const { isKeyboardNav, onListMouseLeave, setList } = useCommandMenuContext();
  const childCount = React.Children.toArray(children).length;

  if (childCount === 0 && emptyMessage) {
    return (
      <div
        className="bg-background-tint-01 p-4"
        role="status"
        aria-live="polite"
      >
        <Text font="secondary-body" color="text-03">
          {emptyMessage}
        </Text>
      </div>
    );
  }

  return (
    <ScrollIndicatorDiv
      role="listbox"
      tabIndex={-1}
      aria-label={t("options.ariaLabel")}
      className="p-1 gap-1 max-h-[60vh] bg-background-tint-01"
      backgroundColor="var(--background-tint-01)"
      containerRef={setList}
      data-command-menu-list
      data-keyboard-nav={isKeyboardNav ? "true" : undefined}
      variant="shadow"
      onMouseLeave={onListMouseLeave}
    >
      {children}
    </ScrollIndicatorDiv>
  );
}

// =============================================================================
// CommandMenu Filter
// =============================================================================

/**
 * CommandMenu Filter Component
 *
 * When `isApplied` is true, renders as a non-interactive group label.
 * Otherwise, renders as a selectable filter with a chevron indicator.
 */
function CommandMenuFilter({
  value,
  children,
  isApplied,
  onSelect,
}: CommandMenuFilterProps) {
  const { highlightedValue, onItemMouseEnter, onItemMouseMove, closeMenu } =
    useCommandMenuContext();

  // When filter is applied, show as group label (non-interactive)
  if (isApplied) {
    return <Divider title={children} />;
  }

  const isHighlighted = value === highlightedValue;

  // Selectable filter - a foldable Divider header, delegates all events to context
  return (
    <div
      data-command-type="filter"
      data-command-item={value}
      role="option"
      aria-selected={isHighlighted}
      tabIndex={-1}
      onMouseEnter={(e) => onItemMouseEnter(e.currentTarget)}
      onMouseMove={(e) => onItemMouseMove(e.currentTarget)}
    >
      <Divider
        title={children}
        foldable
        open={false}
        onOpenChange={onSelect ?? closeMenu}
        interaction={isHighlighted ? "hover" : undefined}
      />
    </div>
  );
}

// =============================================================================
// CommandMenu Item
// =============================================================================

/**
 * CommandMenu Item Component
 *
 * Use rightContent for timestamps, badges, etc.
 */
function CommandMenuItem({
  value,
  icon,
  rightContent,
  onSelect,
  children,
}: CommandMenuItemProps) {
  const { highlightedValue, onItemMouseEnter, onItemMouseMove, closeMenu } =
    useCommandMenuContext();

  const isHighlighted = value === highlightedValue;

  // Resolve rightContent - supports both static ReactNode and render function
  const resolvedRightContent =
    typeof rightContent === "function"
      ? rightContent({ isHighlighted })
      : rightContent;

  return (
    <div
      data-command-item={value}
      data-command-type="item"
      role="option"
      tabIndex={-1}
      aria-selected={isHighlighted}
      onMouseEnter={(e) => onItemMouseEnter(e.currentTarget)}
      onMouseMove={(e) => onItemMouseMove(e.currentTarget)}
    >
      <LineItem
        muted
        icon={icon}
        rightChildren={resolvedRightContent}
        emphasized={isHighlighted}
        selected={isHighlighted}
        onClick={() => {
          onSelect?.(value);
          closeMenu();
        }}
      >
        {children}
      </LineItem>
    </div>
  );
}

// =============================================================================
// CommandMenu Action
// =============================================================================

/**
 * CommandMenu Action Component
 *
 * Uses LineItem with action variant for visual distinction.
 */
function CommandMenuAction({
  value,
  icon,
  shortcut,
  onSelect,
  children,
  defaultHighlight = true,
}: CommandMenuActionProps) {
  const { highlightedValue, onItemMouseEnter, onItemMouseMove, closeMenu } =
    useCommandMenuContext();

  const isHighlighted = value === highlightedValue;

  return (
    <div
      data-command-item={value}
      data-command-type="action"
      data-default-highlight={defaultHighlight}
      role="option"
      tabIndex={-1}
      aria-selected={isHighlighted}
      onMouseEnter={(e) => onItemMouseEnter(e.currentTarget)}
      onMouseMove={(e) => onItemMouseMove(e.currentTarget)}
    >
      <LineItem
        action
        icon={icon}
        rightChildren={
          shortcut ? (
            <Text font="figure-keystroke" color="text-02">
              {shortcut}
            </Text>
          ) : undefined
        }
        emphasized={isHighlighted}
        selected={isHighlighted}
        onClick={() => {
          onSelect?.(value);
          closeMenu();
        }}
      >
        {children}
      </LineItem>
    </div>
  );
}

// =============================================================================
// CommandMenu Footer
// =============================================================================

/**
 * CommandMenu Footer Component
 *
 * Footer section with keyboard hint actions.
 */
function CommandMenuFooter({ leftActions }: CommandMenuFooterProps) {
  return (
    <div className="shrink-0">
      <Section flexDirection="row" justifyContent="start" gap={4} padding={3}>
        {leftActions}
      </Section>
    </div>
  );
}

// =============================================================================
// CommandMenu Footer Action
// =============================================================================

/**
 * CommandMenu Footer Action Component
 *
 * Display-only visual hint showing a keyboard shortcut.
 */
function CommandMenuFooterAction({
  icon: Icon,
  label,
}: CommandMenuFooterActionProps) {
  return (
    <div className="flex items-center gap-1" aria-label={label}>
      <Icon className="w-3.5 h-3.5 stroke-text-02" aria-hidden="true" />
      <Text font="main-ui-body" color="text-03">
        {label}
      </Text>
    </div>
  );
}

// =============================================================================
// Export Compound Component
// =============================================================================

export { useCommandMenuContext };

export default Object.assign(CommandMenuRoot, {
  Content: CommandMenuContent,
  Header: CommandMenuHeader,
  List: CommandMenuList,
  Filter: CommandMenuFilter,
  Item: CommandMenuItem,
  Action: CommandMenuAction,
  Footer: CommandMenuFooter,
  FooterAction: CommandMenuFooterAction,
});
