"use client";

import { useEffect, useRef, useState } from "react";
import type { ExtraProps } from "react-markdown";
import { DISPLAY_MATH_TAG } from "@/lib/answerText/rehypePlugins";
import { useTranslations } from "next-intl";
import { Button, CopyButton, Modal, useCreateModal } from "@opal/components";
import { Hoverable } from "@opal/core";
import { useOverflow } from "@opal/hooks";
import { SvgMaximize2 } from "@opal/icons";
import { cn } from "@opal/utils";
import {
  type CitationResolver,
  tableToCopyContent,
} from "@/lib/timeline/chat/message/tableCopyUtils";

function scrollWithArrowKeys(event: React.KeyboardEvent<HTMLElement>) {
  const element = event.currentTarget;
  if (
    event.target !== element ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    event.shiftKey ||
    element.scrollWidth <= element.clientWidth
  )
    return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    element.scrollLeft += event.key === "ArrowRight" ? 40 : -40;
  }
}

/** A keyboard stop only when the reader can pan the content. */
export function horizontalScrollProps(overflows: boolean, label: string) {
  return overflows
    ? {
        role: "group",
        "aria-label": label,
        tabIndex: 0,
        onKeyDown: scrollWithArrowKeys,
      }
    : {};
}

function DisplayMath({
  node,
  ...props
}: React.ComponentProps<"span"> & ExtraProps) {
  const t = useTranslations("chat.messages");
  const [element, setElement] = useState<HTMLSpanElement | null>(null);
  const overflows = useOverflow(element);
  return (
    <span
      {...props}
      ref={setElement}
      {...horizontalScrollProps(overflows, t("scrollableEquation.label"))}
    />
  );
}

export const DISPLAY_MATH_COMPONENT = { [DISPLAY_MATH_TAG]: DisplayMath };

export function MarkdownTable({
  className,
  children,
  dir,
  node,
  resolveCitation = () => null,
  ...props
}: React.ComponentProps<"table"> &
  ExtraProps & {
    resolveCitation?: CitationResolver;
  }) {
  const t = useTranslations("chat.messages");
  const scrollRef = useRef<HTMLDivElement>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const [layout, setLayout] = useState<"fit" | "scroll" | "expand">("fit");
  const canExpand = layout === "expand";
  // A table taller than its scroller pans down, also when it fits across.
  const [tall, setTall] = useState(false);
  const [expandedScroller, setExpandedScroller] =
    useState<HTMLDivElement | null>(null);
  const expandedOverflows = useOverflow(expandedScroller);
  const modal = useCreateModal();

  useEffect(() => {
    const el = scrollRef.current;
    const wrap = wrapRef.current;
    const table = el?.firstElementChild;
    if (!el || !wrap) return;

    let maxScroll = 0;
    const updateFade = () => {
      // RTL reports a negative scrollLeft, LTR a positive one.
      const fromStart = Math.abs(el.scrollLeft);
      wrap.toggleAttribute("data-overflows", fromStart < maxScroll - 2);
      // The pinned header row and first column take a fill once cells
      // scroll under them.
      wrap.toggleAttribute("data-scrolled", fromStart > 0);
      wrap.toggleAttribute("data-scrolled-down", el.scrollTop > 0);
    };
    const measure = () => {
      const available = el.clientWidth;
      const content = el.scrollWidth;
      maxScroll = content - available;
      const head = el.querySelector("thead");
      if (head) {
        wrap.style.setProperty(
          "--markdown-table-head-height",
          `${head.getBoundingClientRect().height}px`
        );
      }
      if (maxScroll > 0) {
        // The viewport modal reserves a 1rem margin and a 1px border on each side.
        const rem =
          parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
        const expandedWidth = Math.min(
          content,
          window.innerWidth - 2 * rem - 2
        );
        setLayout(expandedWidth - available >= 6 * rem ? "expand" : "scroll");
      } else {
        setLayout("fit");
      }
      setTall(el.scrollHeight > el.clientHeight);
      updateFade();
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    if (table) ro.observe(table);
    window.addEventListener("resize", measure);
    el.addEventListener("scroll", updateFade, { passive: true });

    return () => {
      el.removeEventListener("scroll", updateFade);
      window.removeEventListener("resize", measure);
      ro.disconnect();
    };
  }, []);

  const copyButton = node && (
    <CopyButton
      size="sm"
      getCopyContent={() => {
        const { tsv, html } = tableToCopyContent(node, resolveCitation);
        return { text: tsv, html };
      }}
      tooltip={t("markdownTable.copyButton.label")}
      aria-label={t("markdownTable.copyButton.label")}
      data-testid="markdown-table-copy-button"
    />
  );

  const renderedTable = (
    <table className={cn(className, "my-0!")} {...props}>
      {children}
    </table>
  );

  return (
    // The stamped table dir lifts onto the scroller so scrollLeft semantics
    // and the initial scroll edge follow the table's own direction.
    <div
      ref={wrapRef}
      dir={dir}
      className="markdown-table-card"
      data-copyable={node ? "" : undefined}
      data-expandable={canExpand ? "" : undefined}
    >
      <Hoverable.Root group="markdownTable">
        {/* Before the scroller, so the keyboard reaches the actions first. */}
        {(canExpand || copyButton) && (
          <div className="markdown-table-copy">
            <Hoverable.Item group="markdownTable" variant="appear-on-hover">
              <div className="markdown-table-copy-surface">
                {canExpand && (
                  <Button
                    icon={SvgMaximize2}
                    size="sm"
                    prominence="tertiary"
                    tooltip={t("markdownTable.expandButton.label")}
                    aria-label={t("markdownTable.expandButton.label")}
                    aria-haspopup="dialog"
                    onClick={() => modal.toggle(true)}
                  />
                )}
                {copyButton}
              </div>
            </Hoverable.Item>
          </div>
        )}
        <div
          ref={scrollRef}
          className="markdown-table-breakout"
          {...horizontalScrollProps(
            layout !== "fit" || tall,
            t("markdownTable.scrollArea.label")
          )}
        >
          {renderedTable}
        </div>
      </Hoverable.Root>
      <modal.Provider>
        <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
          <Modal.Content width="viewport">
            <Modal.Header
              title={t("markdownTable.expandedDialog.title")}
              onClose={() => modal.toggle(false)}
            />
            <Modal.Body padding={0}>
              <div
                dir={dir}
                ref={setExpandedScroller}
                {...horizontalScrollProps(
                  expandedOverflows,
                  t("markdownTable.scrollArea.label")
                )}
                className="prose prose-onyx w-full max-w-none markdown-table-breakout markdown-table-expanded"
              >
                {renderedTable}
              </div>
            </Modal.Body>
            {copyButton && <Modal.Footer>{copyButton}</Modal.Footer>}
          </Modal.Content>
        </Modal>
      </modal.Provider>
    </div>
  );
}

/** Table cells hold their text in a block, so the text's own 2px padding
 * applies to every wrapped line. */
export function MarkdownTableHeaderCell({
  node,
  children,
  ...props
}: React.ComponentProps<"th"> & ExtraProps) {
  return (
    <th {...props}>
      <span className="markdown-table-cell-text">{children}</span>
    </th>
  );
}

export function MarkdownTableCell({
  node,
  children,
  ...props
}: React.ComponentProps<"td"> & ExtraProps) {
  return (
    <td {...props}>
      <span className="markdown-table-cell-text">{children}</span>
    </td>
  );
}
