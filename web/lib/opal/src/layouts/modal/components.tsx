"use client";

import React from "react";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import type { ContentColor } from "@opal/layouts/content/components";
import { Button, Modal, Text, type TextColor } from "@opal/components";
import { useModalClose } from "@opal/components/modal/context";
import { useOpalStrings } from "@opal/strings";

type ModalBodyProps = React.ComponentProps<typeof Modal.Body>;

type ConfirmationModalProps = {
  icon: IconFunctionComponent;
  /** Colour mode of the header icon and title, as on `Content`. */
  color?: ContentColor;
  /** Overrides the title colour only; the icon keeps `color`'s. */
  titleColor?: Exclude<TextColor, "inherit">;
  title: string | RichStr;
  description?: string | RichStr;

  /** Body content. Plain strings render as `text-03` body copy. */
  children?: React.ReactNode;

  /** The confirm action, rendered in the footer after Cancel unless `hideCancel`. */
  submit: React.ReactNode;

  /** Label for the Cancel button. Defaults to the translated "Cancel". */
  cancelLabel?: string | RichStr;

  hideCancel?: boolean;

  /**
   * Closes the modal. When passed, the caller owns closing, so it can refuse
   * (e.g. while a request runs); `undefined` hides Cancel and the X. When
   * omitted, the `useCreateModal` owner closes it.
   */
  onClose?: () => void;

  /** Gray body background separating it from the header and footer. */
  twoTone?: boolean;

  /**
   * The body's padding. Set `2` with `gap={0}` for a body built from the
   * input layouts (`InputPadder`, a borderless `Card`). @default 4
   */
  padding?: ModalBodyProps["padding"];

  /** The space between the body's children. @default 4 */
  gap?: ModalBodyProps["gap"];
};

/**
 * Prebuilt small confirm dialog on `Modal`: icon header, body, Cancel plus
 * a caller-supplied submit action. Renders open, so mount it inside the
 * `Provider` from `useCreateModal`; closing goes through `onClose`, or the
 * owner when `onClose` is omitted.
 */
function ConfirmationModalLayout(props: ConfirmationModalProps) {
  const strings = useOpalStrings();
  const {
    icon,
    color,
    titleColor,
    title,
    description,
    children,
    submit,
    cancelLabel,
    hideCancel,
    onClose: externalOnClose,
    twoTone = true,
    padding = 4,
    gap = 4,
  } = props;
  const ownerClose = useModalClose();
  // `onClose={undefined}` (e.g. while busy) means "not closable", so only an
  // omitted prop falls back to the owner.
  const close = "onClose" in props ? externalOnClose : ownerClose;
  const closingRef = React.useRef(false);
  const canClose = close !== undefined;

  // The header X sits inside DialogPrimitive.Close AND carries onClick, so
  // one click reaches here twice (directly and via onOpenChange). Dedupe
  // within that event only, so a close the caller declined can be retried.
  const onClose = () => {
    if (!close || closingRef.current) return;
    closingRef.current = true;
    queueMicrotask(() => {
      closingRef.current = false;
    });
    close();
  };

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={icon}
          color={color}
          titleColor={titleColor}
          title={title}
          description={description}
          onClose={canClose ? onClose : undefined}
        />
        <Modal.Body twoTone={twoTone} padding={padding} gap={gap}>
          {typeof children === "string" ? (
            <Text as="p" color="text-03">
              {children}
            </Text>
          ) : (
            children
          )}
        </Modal.Body>
        <Modal.Footer wrap>
          {!hideCancel && canClose && (
            <Button prominence="secondary" onClick={onClose}>
              {cancelLabel ?? strings.confirmationModalCancel}
            </Button>
          )}
          {submit}
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}

export { ConfirmationModalLayout, type ConfirmationModalProps };
