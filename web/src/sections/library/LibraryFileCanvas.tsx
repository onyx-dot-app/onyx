"use client";

import {
  createContext,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  type ReactNode,
} from "react";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import type { RichNodes } from "@opal/types";

/**
 * The line under a document's title: "Drafted by Onyx for Dana · Nov 18";
 * rich when "Drafted by Onyx" links to the chat.
 */
export type DocumentMeta = string | RichNodes;

interface ScrollMemoryValue {
  get: () => number;
  set: (top: number) => void;
}

/** The last scroll position of the paper canvas, kept across versions. */
const ScrollMemory = createContext<ScrollMemoryValue | null>(null);

interface ChildrenProps {
  children: ReactNode;
}

/**
 * Keeps the scroll position of the paper for the versions that arrive live.
 * It mounts with the live view, so an explicit choice of version starts
 * from the top.
 */
export function LiveScrollScope({ children }: ChildrenProps) {
  const scrollTop = useRef(0);
  const memory = useMemo<ScrollMemoryValue>(
    () => ({
      get: () => scrollTop.current,
      set: (top) => {
        scrollTop.current = top;
      },
    }),
    []
  );
  return (
    <ScrollMemory.Provider value={memory}>{children}</ScrollMemory.Provider>
  );
}

/**
 * The gray canvas that scrolls a paper document; on a phone the paper fills
 * it. A new canvas of the same file goes back to the kept position; while
 * the content still renders (a Word file), it tries again as the content
 * grows, until the person scrolls.
 */
interface ScrollCanvasProps extends ChildrenProps {
  /** White, with no margin: the document is the page, not paper on it. */
  plain?: boolean;
}

export function ScrollCanvas({ plain = false, children }: ScrollCanvasProps) {
  const memory = useContext(ScrollMemory);
  const canvasRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const canvas = canvasRef.current;
    const target = memory?.get() ?? 0;
    if (!canvas || target === 0) return;
    const restore = () => {
      canvas.scrollTop = target;
      return canvas.scrollTop === target;
    };
    if (restore()) return;
    const observer = new ResizeObserver(() => {
      if (restore()) observer.disconnect();
    });
    if (canvas.firstElementChild) observer.observe(canvas.firstElementChild);
    const stop = () => observer.disconnect();
    canvas.addEventListener("wheel", stop, { once: true });
    canvas.addEventListener("touchstart", stop, { once: true });
    canvas.addEventListener("keydown", stop, { once: true });
    return () => {
      stop();
      canvas.removeEventListener("wheel", stop);
      canvas.removeEventListener("touchstart", stop);
      canvas.removeEventListener("keydown", stop);
    };
  }, [memory]);
  return (
    <div
      ref={canvasRef}
      data-testid="library-scroll-canvas"
      onScroll={(event) => {
        memory?.set(event.currentTarget.scrollTop);
      }}
      className={cn(
        "h-full overflow-y-auto",
        plain
          ? "bg-background-neutral-00"
          : "bg-background-neutral-01 md:px-8 md:py-10"
      )}
    >
      {children}
    </div>
  );
}

/** The gray canvas around a card that fills it, such as a sheet. */
export function FillCanvas({ children }: ChildrenProps) {
  return (
    <div className="h-full min-h-0 bg-background-neutral-01 md:p-6">
      <Section alignItems="stretch" justifyContent="start" gap={0}>
        {children}
      </Section>
    </div>
  );
}

interface PaperProps extends ChildrenProps {
  wide?: boolean;
}

/** White paper, centered on the canvas. */
export function Paper({ wide = false, children }: PaperProps) {
  return (
    <div
      data-testid="library-file-paper"
      className={cn(
        "mx-auto w-full overflow-hidden bg-background-neutral-00 md:rounded-12 md:shadow-02",
        wide ? "max-w-[64rem]" : "max-w-[47.5rem]"
      )}
    >
      {children}
    </div>
  );
}

interface DocumentPaperProps extends ChildrenProps {
  title: string;
  meta: DocumentMeta;
}

/** A text document on paper, under its title and meta line. */
export function DocumentPaper({ title, meta, children }: DocumentPaperProps) {
  return (
    <ScrollCanvas>
      <Paper>
        <div className="px-5 py-8 md:px-16 md:py-14">
          <Section
            gap={1}
            alignItems="start"
            height="auto"
            className="mb-8 [overflow-wrap:anywhere]"
          >
            <Text as="h1" font="heading-headline" color="text-05">
              {title}
            </Text>
            <Text as="p" font="secondary-body" color="text-03">
              {meta}
            </Text>
          </Section>
          {children}
        </div>
      </Paper>
    </ScrollCanvas>
  );
}

interface DocumentPageProps extends ChildrenProps {
  /** Plain text, or the document's own rendered level-one heading. */
  title: ReactNode;
  meta: DocumentMeta;
}

/**
 * A Markdown document as the page itself, with no paper around it: Markdown
 * has no pages. Its title and meta line head one reading column.
 */
export function DocumentPage({ title, meta, children }: DocumentPageProps) {
  return (
    <ScrollCanvas plain>
      <div
        data-testid="library-document-page"
        className="mx-auto w-full max-w-[45rem] px-5 pb-16 pt-8 md:px-8 md:pt-12"
      >
        <Section
          gap={0.5}
          alignItems="start"
          height="auto"
          className="mb-8 [overflow-wrap:anywhere]"
        >
          {typeof title === "string" ? (
            <Text as="h1" font="heading-hero" color="text-05">
              {title}
            </Text>
          ) : (
            <div className="w-full [&_h1]:mb-0!">{title}</div>
          )}
          <Text as="p" font="secondary-body" color="text-03">
            {meta}
          </Text>
        </Section>
        {children}
      </div>
    </ScrollCanvas>
  );
}
