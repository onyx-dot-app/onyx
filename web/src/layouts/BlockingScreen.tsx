"use client";

import * as Dialog from "@radix-ui/react-dialog";
import { AuthLayouts } from "@opal/layouts";

interface BlockingScreenProps {
  children: React.ReactNode;
  contentRef?: React.Ref<HTMLDivElement>;
}

/** A full-screen dialog over the app that Escape and outside clicks cannot
 * close: the app waits until its content is done. Name it with
 * `BlockingScreenTitle`. */
export function BlockingScreen({ children, contentRef }: BlockingScreenProps) {
  return (
    <Dialog.Root open modal>
      <Dialog.Portal>
        <Dialog.Content
          aria-describedby={undefined}
          onEscapeKeyDown={(event) => event.preventDefault()}
          onPointerDownOutside={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}
          ref={contentRef}
          className="fixed inset-0 z-(--z-modal-overlay) overflow-y-auto bg-background focus:outline-hidden"
        >
          <AuthLayouts.Root>{children}</AuthLayouts.Root>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

interface BlockingScreenTitleProps {
  children: React.ReactNode;
}

/** The screen's heading, which names the dialog. */
export function BlockingScreenTitle({ children }: BlockingScreenTitleProps) {
  return (
    <Dialog.Title asChild>
      <div>{children}</div>
    </Dialog.Title>
  );
}
