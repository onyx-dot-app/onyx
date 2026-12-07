"use client";

import React from "react";
import * as PopoverPrimitive from "@radix-ui/react-popover";
import { cn } from "@opal/utils";
import { contextualMenuWidthToCss, spacingToRem } from "@opal/shared";
import { Divider, ShadowDiv } from "@opal/components";
import type { ContextualMenuWidth, Spacing, WithoutStyles } from "@opal/types";
import { Section } from "@opal/layouts";
import { ModalPortalContext } from "@opal/components/modal/context";
import { AncestorDimsBoundary } from "@opal/core/disabled/context";

/**
 * Popover Root Component
 *
 * Wrapper around Radix Popover.Root for managing popover state.
 *
 * @example
 * ```tsx
 * <Popover open={isOpen} onOpenChange={setIsOpen}>
 *   <Popover.Trigger>
 *     <button>Open</button>
 *   </Popover.Trigger>
 *   <Popover.Content>
 *     {/* Popover content *\/}
 *   </Popover.Content>
 * </Popover>
 * ```
 */
const PopoverRoot = PopoverPrimitive.Root;

/**
 * Popover Trigger Component
 *
 * Button or element that triggers the popover to open.
 *
 * @example
 * ```tsx
 * <Popover.Trigger asChild>
 *   <button>Click me</button>
 * </Popover.Trigger>
 * ```
 */
const PopoverTrigger = PopoverPrimitive.Trigger;

/**
 * Popover Anchor Component
 *
 * An optional element to position the popover relative to.
 *
 * @example
 * ```tsx
 * <Popover>
 *   <Popover.Anchor asChild>
 *     <div>Anchor element</div>
 *   </Popover.Anchor>
 *   <Popover.Trigger>
 *     <button>Click me</button>
 *   </Popover.Trigger>
 *   <Popover.Content>
 *     {/* This will be positioned relative to the anchor *\/}
 *   </Popover.Content>
 * </Popover>
 * ```
 */
const PopoverAnchor = PopoverPrimitive.Anchor;

/**
 * Popover Close Component
 *
 * Element that closes the popover when clicked.
 *
 * @example
 * ```tsx
 * <Popover.Close asChild>
 *   <button>Close</button>
 * </Popover.Close>
 * ```
 */
const PopoverClose = PopoverPrimitive.Close;

/**
 * Popover Content Component
 *
 * The main popover container with default styling.
 *
 * @param width - Width of the popover. Default: "fit"
 *
 * @example
 * ```tsx
 * <Popover.Content align="start" sideOffset={8}>
 *   <div>Popover content here</div>
 * </Popover.Content>
 *
 * // A contextual-menu step: 60 is 15rem
 * <Popover.Content width={60}>
 *   <div>15rem wide content</div>
 * </Popover.Content>
 *
 * // 17.5rem
 * <Popover.Content width={70}>
 *   <div>17.5rem wide content</div>
 * </Popover.Content>
 * ```
 */
/** A contextual-menu step (shared with Dropdown), the content's own width
 * (`"fit"`), or the trigger's width (`"trigger"`). */
type PopoverWidth = ContextualMenuWidth | "fit" | "trigger";
interface PopoverContentProps extends WithoutStyles<
  React.ComponentPropsWithoutRef<typeof PopoverPrimitive.Content>
> {
  width?: PopoverWidth;
  /** Inner padding, as a {@link Spacing} step (`N / 4` rem). @default 1 */
  padding?: Spacing;
  /** Gap between children, as a {@link Spacing} step (`N / 4` rem). @default 0 */
  gap?: Spacing;
  ref?: React.Ref<React.ComponentRef<typeof PopoverPrimitive.Content>>;
}
function PopoverContent({
  width = "fit",
  align = "center",
  sideOffset = 4,
  // Defaulted here rather than written before the spread: a spread copies a
  // key even when its value is `undefined`, so `collisionPadding={maybe}`
  // would replace this rather than fall back to it.
  collisionPadding = 8,
  padding = 1,
  gap = 0,
  ref,
  ...props
}: PopoverContentProps) {
  return (
    // The popover portals to the body, above the modal, and runs its own
    // focus scope. Popups inside it portal to the body too, so they paint
    // above it.
    <ModalPortalContext.Provider value={null}>
      <AncestorDimsBoundary>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            ref={ref}
            align={align}
            sideOffset={sideOffset}
            collisionPadding={collisionPadding}
            className={cn(
              "bg-background-neutral-00 z-popover rounded-12 border shadow-md data-[state=open]:animate-in data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:fade-in-0 data-[state=closed]:zoom-out-95 data-[state=open]:zoom-in-95 data-[side=bottom]:slide-in-from-top-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2",
              "flex flex-col",
              "max-h-(--radix-popover-content-available-height)",
              "max-w-(--radix-popover-content-available-width)",
              "overflow-hidden",
              width === "fit" && "w-fit",
              width === "trigger" && "w-(--radix-popover-trigger-width)"
            )}
            style={{
              padding: spacingToRem(padding),
              gap: spacingToRem(gap),
              width:
                typeof width === "number"
                  ? contextualMenuWidthToCss(width)
                  : undefined,
            }}
            {...props}
          />
        </PopoverPrimitive.Portal>
      </AncestorDimsBoundary>
    </ModalPortalContext.Provider>
  );
}

const Popover = Object.assign(PopoverRoot, {
  Trigger: PopoverTrigger,
  Anchor: PopoverAnchor,
  Content: PopoverContent,
  Close: PopoverClose,
  Menu: PopoverMenu,
});

// ============================================================================
// Common Layouts
// ============================================================================

function SeparatorHelper() {
  return <Divider paddingPerpendicular={0} />;
}

/**
 * Popover Menu Component
 *
 * Converts a list of React nodes into a vertical menu with automatic divider handling.
 *
 * @remarks
 * - Treats `null` values as divider lines
 * - Filters out `undefined` and `false` values
 * - Removes separators at the beginning and end of the list
 *
 * @example
 * ```tsx
 * <Popover>
 *   <Popover.Trigger asChild>
 *     <button>Options</button>
 *   </Popover.Trigger>
 *   <Popover.Content>
 *     <Popover.Menu>
 *       <MenuItem>Option 1</MenuItem>
 *       <MenuItem>Option 2</MenuItem>
 *       {null}  {/* Separator line *\/}
 *       <MenuItem>Option 3</MenuItem>
 *     </Popover.Menu>
 *   </Popover.Content>
 * </Popover>
 *
 * // With footer
 * <Popover.Menu
 *   footer={<Button>Apply</Button>}
 * >
 *   <MenuItem>Item 1</MenuItem>
 *   <MenuItem>Item 2</MenuItem>
 * </Popover.Menu>
 * ```
 */
interface PopoverMenuProps {
  children?: React.ReactNode[];
  footer?: React.ReactNode;
  gap?: Spacing;

  // Ref for the scrollable container (useful for programmatic scrolling)
  scrollContainerRef?: React.RefObject<HTMLDivElement | null>;
}
function PopoverMenu({
  children,
  footer,
  gap = 4,
  scrollContainerRef,
}: PopoverMenuProps) {
  if (!children) return null;

  const definedChildren = children.filter(
    (child) => child !== undefined && child !== false
  );
  const filteredChildren = definedChildren.filter((child, index) => {
    if (child !== null) return true;
    return index !== 0 && index !== definedChildren.length - 1;
  });

  return (
    <Section
      alignItems="stretch"
      height="auto"
      gap={gap}
      className="flex-1 min-h-0"
    >
      <ShadowDiv
        scrollContainerRef={scrollContainerRef}
        className="flex flex-col gap-1 max-h-80 w-full"
      >
        {filteredChildren.map((child, index) => (
          <div key={index}>
            {child === undefined ? (
              <></>
            ) : child === null ? (
              // Render `null`s as divider lines
              <SeparatorHelper />
            ) : (
              child
            )}
          </div>
        ))}
      </ShadowDiv>
      {footer && (
        <>
          <SeparatorHelper />
          {footer}
        </>
      )}
    </Section>
  );
}

export { Popover, PopoverMenu, type PopoverMenuProps };
