"use client";

import "@opal/components/modal/styles.css";

import React from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import type {
  IconFunctionComponent,
  RichStr,
  SizeVariants,
  WithoutStyles,
} from "@opal/types";
import type { ContentColor } from "@opal/layouts/content/components";
import { Button, ShadowDiv, Tooltip } from "@opal/components";
import { Content, Section, type SectionProps } from "@opal/layouts";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { SvgX } from "@opal/icons";
import useContainerCenter from "@opal/hooks/useContainerCenter";
import useEventListener from "@opal/hooks/useEventListener";
import {
  ModalPortalContext,
  useModalOwner,
} from "@opal/components/modal/context";
import { useOpalStrings } from "@opal/strings";
import { AncestorDimsBoundary } from "@opal/core/disabled/context";

// ---------------------------------------------------------------------------
// Root + Overlay
// ---------------------------------------------------------------------------

type ModalRootProps = React.ComponentProps<typeof DialogPrimitive.Root>;

/**
 * Radix's root. Under a `useCreateModal` owner that is closing, it closes
 * too, so the modal animates out before the owner unmounts it.
 */
function ModalRoot({ open, ...props }: ModalRootProps) {
  const owner = useModalOwner();
  const isOpen = owner && !owner.isOpen ? false : open;
  return (
    <ModalOpenContext.Provider value={isOpen ?? false}>
      <DialogPrimitive.Root open={isOpen} {...props} />
    </ModalOpenContext.Provider>
  );
}

/** Registers the card with its owner, which unmounts once no card is left. */
function ModalExitSignal() {
  // A stable store method, so this runs only on mount and unmount.
  const registerCard = useModalOwner()?.registerCard;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- registers the card with the modal owner store until unmount
  React.useEffect(() => registerCard?.(), [registerCard]);
  return null;
}

/** Whether the enclosing modal is open, so a nested modal knows when it
 *  starts to close. */
const ModalOpenContext = React.createContext(false);

/**
 * The modal card that encloses this point of the React tree, if any. A modal
 * opened from inside another covers it: the one below slides out to the
 * start side, the new one slides in from the end side, and Back reverses it.
 */
interface ModalStackValue {
  depth: number;
  setCovered: (covered: boolean) => void;
}

const ModalStackContext = React.createContext<ModalStackValue | null>(null);

interface ModalOverlayProps extends WithoutStyles<
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Overlay>
> {
  ref?: React.Ref<React.ComponentRef<typeof DialogPrimitive.Overlay>>;
}

function ModalOverlay({ ref, ...props }: ModalOverlayProps) {
  return (
    <DialogPrimitive.Overlay
      ref={ref}
      className="opal-modal-overlay"
      {...props}
    />
  );
}

/** A persistent backdrop for flows that switch between Content screens. */
function ModalBackdrop() {
  return (
    <DialogPrimitive.Portal>
      <ModalOverlay />
    </DialogPrimitive.Portal>
  );
}

// ---------------------------------------------------------------------------
// Context
// ---------------------------------------------------------------------------

// Shared by Content and Header: the close-button ref receives focus on a
// guarded close attempt, and setHasDescription drives aria-describedby.
interface ModalContextValue {
  closeButtonRef: React.RefObject<HTMLDivElement | null>;
  setHasDescription: (value: boolean) => void;
}

const ModalContext = React.createContext<ModalContextValue | null>(null);

const useModalContext = () => {
  const context = React.useContext(ModalContext);
  if (!context) {
    throw new Error("Modal compound components must be used within Modal");
  }
  return context;
};

type ModalWidth = Extract<SizeVariants, "sm" | "md" | "lg" | "xl" | "full">;
type ModalHeight = Extract<SizeVariants, "fit" | "sm" | "lg" | "full">;

// ---------------------------------------------------------------------------
// Content
// ---------------------------------------------------------------------------

interface ModalContentProps extends WithoutStyles<
  React.ComponentPropsWithoutRef<typeof DialogPrimitive.Content>
> {
  ref?: React.Ref<React.ComponentRef<typeof DialogPrimitive.Content>>;

  width?: ModalWidth;
  height?: ModalHeight;
  /** CSS length limiting the modal height, within the available viewport. */
  maxHeight?: string;

  /**
   * Two-stage close guard: once the user has typed into any text input in
   * the modal, the first Escape/outside-click focuses the close button
   * instead of closing, and the second closes.
   */
  preventAccidentalClose?: boolean;

  skipOverlay?: boolean;

  background?: "default" | "gray";

  /**
   * Content rendered below the modal card with 1rem separation. Stays inside
   * DialogPrimitive.Content so focus management covers it.
   */
  bottomSlot?: React.ReactNode;
}

/** A toast sits outside the dialog, but using it must not close the modal. */
function isToastEvent(e: Event): boolean {
  return (
    e.target instanceof Element &&
    e.target.closest(".opal-toast-viewport") !== null
  );
}

function ModalContent({
  ref,
  children,
  width = "xl",
  height = "fit",
  maxHeight,
  preventAccidentalClose = true,
  skipOverlay = false,
  background = "default",
  bottomSlot,
  ...props
}: ModalContentProps) {
  const closeButtonRef = React.useRef<HTMLDivElement>(null);
  const parent = React.useContext(ModalStackContext);
  const isOpen = React.useContext(ModalOpenContext);
  const depth = parent ? parent.depth + 1 : 0;
  // Covered by a modal opened from this one.
  const [covered, setCovered] = React.useState(false);
  const stack = React.useMemo(() => ({ depth, setCovered }), [depth]);
  // A nested modal covers its parent while open; it uncovers it as soon as it
  // starts to close, so both cards slide at once.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- tells the parent modal it is covered while this one is open, and uncovers it on unmount
  React.useEffect(() => {
    if (!parent) return;
    parent.setCovered(isOpen);
    return () => parent.setCovered(false);
  }, [parent, isOpen]);
  const [hasAttemptedClose, setHasAttemptedClose] = React.useState(false);
  const [hasDescription, setHasDescription] = React.useState(false);
  const hasUserTypedRef = React.useRef(false);

  const resetState = React.useCallback(() => {
    setHasAttemptedClose(false);
    hasUserTypedRef.current = false;
  }, []);

  // Trusted input events on text fields mark the modal dirty for the
  // accidental-close guard.
  const handleInput = React.useCallback((e: Event) => {
    if (hasUserTypedRef.current) return;
    if (!e.isTrusted) return;

    const target = e.target as HTMLElement;
    if (
      !(
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement
      )
    ) {
      return;
    }
    if (
      target.type === "hidden" ||
      target.type === "submit" ||
      target.type === "button" ||
      target.type === "checkbox" ||
      target.type === "radio"
    ) {
      return;
    }
    hasUserTypedRef.current = true;
  }, []);

  const [contentNode, setContentNode] = React.useState<HTMLDivElement | null>(
    null
  );

  useEventListener(contentNode, "input", handleInput, { capture: true });

  const handleInteractOutside = React.useCallback(
    (e: Event) => {
      if (!preventAccidentalClose) {
        setHasAttemptedClose(false);
        return;
      }
      if (hasUserTypedRef.current) {
        if (!hasAttemptedClose) {
          e.preventDefault();
          setHasAttemptedClose(true);
          setTimeout(() => {
            closeButtonRef.current?.focus();
          }, 0);
        } else {
          setHasAttemptedClose(false);
        }
      } else {
        setHasAttemptedClose(false);
      }
    },
    [preventAccidentalClose, hasAttemptedClose]
  );

  const handleRef = React.useCallback(
    (node: HTMLDivElement | null) => {
      if (typeof ref === "function") {
        ref(node);
      } else if (ref) {
        ref.current = node;
      }
      setContentNode(node);
    },
    [ref]
  );

  // Center horizontally on [data-main-container] when present (the content
  // area beside the sidebar) instead of the viewport.
  const { centerX, hasContainerCenter } = useContainerCenter();

  const containerStyle: React.CSSProperties | undefined = hasContainerCenter
    ? ({
        left: centerX,
        "--tw-enter-translate-x": "-50%",
        "--tw-exit-translate-x": "-50%",
      } as React.CSSProperties)
    : undefined;

  const layerStyle =
    depth > 0
      ? ({ "--opal-modal-depth": depth } as React.CSSProperties)
      : undefined;
  const positionerStyle =
    maxHeight || layerStyle
      ? {
          ...containerStyle,
          ...layerStyle,
          ...(maxHeight && {
            maxHeight: `min(${maxHeight}, var(--opal-modal-available-height))`,
          }),
        }
      : containerStyle;

  const positionerData = {
    "data-width": width,
    ...(depth > 0 && { "data-nested": "" }),
    ...(covered && { "data-covered": "" }),
    ...(!hasContainerCenter && { "data-viewport-centered": "" }),
  };

  // Internal handlers are defined after the props spread so callers cannot
  // replace them. Each forwards to the caller's handler.
  const dialogEventHandlers = {
    ...(!hasDescription && { "aria-describedby": undefined }),
    ...props,
    onOpenAutoFocus: (e: Event) => {
      resetState();
      props.onOpenAutoFocus?.(e);
    },
    onCloseAutoFocus: (e: Event) => {
      resetState();
      props.onCloseAutoFocus?.(e);
    },
    onEscapeKeyDown: (e: KeyboardEvent) => {
      handleInteractOutside(e);
      props.onEscapeKeyDown?.(e);
    },
    onPointerDownOutside: (
      e: Parameters<
        NonNullable<
          React.ComponentPropsWithoutRef<
            typeof DialogPrimitive.Content
          >["onPointerDownOutside"]
        >
      >[0]
    ) => {
      if (isToastEvent(e)) {
        e.preventDefault();
        return;
      }
      handleInteractOutside(e);
      props.onPointerDownOutside?.(e);
    },
    // Covers focus moving out too, e.g. onto a toast's close button.
    onInteractOutside: (
      e: Parameters<
        NonNullable<
          React.ComponentPropsWithoutRef<
            typeof DialogPrimitive.Content
          >["onInteractOutside"]
        >
      >[0]
    ) => {
      if (isToastEvent(e)) {
        e.preventDefault();
        return;
      }
      props.onInteractOutside?.(e);
    },
  };

  return (
    <ModalContext.Provider
      value={{
        closeButtonRef,
        setHasDescription,
      }}
    >
      <ModalStackContext.Provider value={stack}>
        <ModalPortalContext.Provider value={contentNode}>
          <AncestorDimsBoundary>
            <DialogPrimitive.Portal>
              {/* A nested modal shares the backdrop of the modal below. */}
              {!skipOverlay && !parent && <ModalOverlay />}
              <DialogPrimitive.Content
                ref={handleRef}
                style={positionerStyle}
                className="opal-modal-positioner opal-modal-stack"
                {...positionerData}
                {...dialogEventHandlers}
              >
                <div
                  className="opal-modal-card"
                  data-height={height}
                  data-background={background}
                >
                  {children}
                </div>
                {bottomSlot && (
                  <div className="opal-modal-bottom-slot">{bottomSlot}</div>
                )}
                <ModalExitSignal />
              </DialogPrimitive.Content>
            </DialogPrimitive.Portal>
          </AncestorDimsBoundary>
        </ModalPortalContext.Provider>
      </ModalStackContext.Provider>
    </ModalContext.Provider>
  );
}

// ---------------------------------------------------------------------------
// Header
// ---------------------------------------------------------------------------

/**
 * Header with icon, title, description, and close button (Figma
 * Modal/Header). Omitting `icon` yields the icon-less minimal variant.
 * `children` render below the title stack (e.g. a search input).
 */
interface ModalHeaderProps extends Omit<WithoutStyles<SectionProps>, "title"> {
  ref?: React.Ref<HTMLDivElement>;
  icon?: IconFunctionComponent;
  moreIcon1?: IconFunctionComponent;
  moreIcon2?: IconFunctionComponent;
  /** Colour of the icon and title, as on `Content`. */
  color?: ContentColor;
  title: string | RichStr;
  description?: string | RichStr;
  onClose?: () => void;
}

function ModalHeader({
  ref,
  icon,
  moreIcon1,
  moreIcon2,
  color,
  title,
  description,
  onClose,
  children,
  /*
   * Defaulted here rather than written before the spread below: a spread
   * copies a key even when its value is `undefined`, so a caller writing
   * `prop={condition ? x : undefined}` would replace the default rather than
   * fall back to it.
   */
  padding = 2,
  alignItems = "start",
  height = "fit",
  ...props
}: ModalHeaderProps) {
  const { closeButtonRef, setHasDescription } = useModalContext();
  const strings = useOpalStrings();

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes whether a description exists to Modal.Content, which renders above the header and passes aria-describedby to Radix
  React.useLayoutEffect(() => {
    setHasDescription(!!description);
  }, [description, setHasDescription]);

  const [pointerOverClose, setPointerOverClose] = React.useState(false);

  const closeButton = onClose && (
    <div
      tabIndex={-1}
      ref={closeButtonRef as React.RefObject<HTMLDivElement>}
      className="opal-modal-close-focus"
    >
      {/* Pointer-only tooltip: an open tooltip takes the first Escape, so a
          tooltip on the auto-focused close button would stop Escape from
          closing the modal. */}
      <Tooltip
        tooltip={strings.close}
        side="start"
        suppressed={!pointerOverClose}
      >
        <DialogPrimitive.Close asChild>
          <Button
            aria-label={strings.close}
            icon={SvgX}
            prominence="tertiary"
            size="sm"
            onClick={onClose}
            onPointerEnter={() => setPointerOverClose(true)}
            onPointerLeave={() => setPointerOverClose(false)}
          />
        </DialogPrimitive.Close>
      </Tooltip>
    </div>
  );

  return (
    <Section
      ref={ref}
      padding={padding}
      alignItems={alignItems}
      height={height}
      {...props}
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="start"
        gap={0}
        padding={2}
      >
        <div className="opal-modal-header-content">
          <div className="opal-modal-header-close">{closeButton}</div>
          <DialogPrimitive.Title asChild>
            <div>
              <Content
                font="heading-section"
                orientation="stacked"
                icon={icon}
                moreIcon1={moreIcon1}
                moreIcon2={moreIcon2}
                color={color}
                title={title}
                description={description}
              />
              {description && (
                <DialogPrimitive.Description className="opal-modal-a11y-description">
                  {toPlainString(description)}
                </DialogPrimitive.Description>
              )}
            </div>
          </DialogPrimitive.Title>
        </div>
      </Section>
      {children}
    </Section>
  );
}

// ---------------------------------------------------------------------------
// Body + Footer
// ---------------------------------------------------------------------------

interface ModalBodyProps extends WithoutStyles<SectionProps> {
  ref?: React.Ref<HTMLDivElement>;
  /** Gray body background separating it from the header/footer. */
  twoTone?: boolean;
}

function ModalBody({
  ref,
  twoTone = true,
  children,
  /*
   * Defaulted here rather than written before the spread below: a spread
   * copies a key even when its value is `undefined`, so a caller writing
   * `prop={condition ? x : undefined}` would replace the default rather than
   * fall back to it.
   */
  height = "auto",
  padding = 4,
  gap = 4,
  alignItems = "start",
  ...props
}: ModalBodyProps) {
  return (
    <div
      ref={ref}
      className="opal-modal-body"
      {...(twoTone && { "data-two-tone": "" })}
    >
      {/* The background stays on the body, so the mask fades only content. */}
      <ShadowDiv
        variant={{ top: "shadow", bottom: "mask" }}
        containerClassName="opal-modal-body-frame"
        className="opal-modal-body-scroll"
      >
        <Section
          height={height}
          padding={padding}
          gap={gap}
          alignItems={alignItems}
          {...props}
        >
          {children}
        </Section>
      </ShadowDiv>
    </div>
  );
}

interface ModalFooterProps extends WithoutStyles<SectionProps> {
  ref?: React.Ref<HTMLDivElement>;
}

function ModalFooter({
  ref,
  /*
   * Defaulted here rather than written before the spread below: a spread
   * copies a key even when its value is `undefined`, so a caller writing
   * `prop={condition ? x : undefined}` would replace the default rather than
   * fall back to it.
   */
  flexDirection = "row",
  justifyContent = "end",
  gap = 2,
  padding = 4,
  height = "fit",
  ...props
}: ModalFooterProps) {
  return (
    <Section
      ref={ref}
      flexDirection={flexDirection}
      justifyContent={justifyContent}
      gap={gap}
      padding={padding}
      height={height}
      {...props}
    />
  );
}

/**
 * Modal (Figma Modal): Radix Dialog compound. `Modal` is the Radix root
 * (`open`/`onOpenChange`). Content renders the scrim, positioning, and
 * card. Header/Body/Footer are the card's sections.
 */
const Modal = Object.assign(ModalRoot, {
  Content: ModalContent,
  Backdrop: ModalBackdrop,
  Header: ModalHeader,
  Body: ModalBody,
  Footer: ModalFooter,
});

// ---------------------------------------------------------------------------
// Common layouts
// ---------------------------------------------------------------------------

interface BasicModalFooterProps {
  left?: React.ReactNode;
  cancel?: React.ReactNode;
  submit?: React.ReactNode;
  /** Put navigation above actions on narrow screens. Requires a wrapping footer. */
  stackOnSmallScreens?: boolean;
}

/** Footer layout with an optional left slot and right-aligned cancel/submit. */
function BasicModalFooter({
  left,
  cancel,
  submit,
  stackOnSmallScreens = false,
}: BasicModalFooterProps) {
  return (
    <>
      {left && (
        <Section
          alignItems="start"
          className={stackOnSmallScreens ? "sm:w-auto sm:flex-1" : undefined}
        >
          {left}
        </Section>
      )}
      {(cancel || submit) && (
        <Section
          flexDirection="row"
          justifyContent="end"
          gap={2}
          wrap={stackOnSmallScreens}
          className={stackOnSmallScreens ? "sm:w-auto" : undefined}
        >
          {cancel}
          {submit}
        </Section>
      )}
    </>
  );
}

export {
  Modal,
  BasicModalFooter,
  type ModalContentProps,
  type ModalHeaderProps,
  type ModalBodyProps,
  type BasicModalFooterProps,
};
