"use client";

import { memo, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, CodePanel, useCreateModal } from "@opal/components";
import { useOverflow } from "@opal/hooks";
import { SvgAlertCircle, SvgCode, SvgEye, SvgMaximize2 } from "@opal/icons";
import { Content } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";
import { horizontalScrollProps } from "@/lib/answerText/scrollableMarkdown";
import {
  cachedMermaid,
  renderMermaid,
  type MermaidRender,
} from "@/lib/answerText/mermaid";
import { MERMAID_FONT_SIZE } from "@/lib/answerText/mermaidTheme";
import { MermaidImage, MermaidViewer } from "@/lib/answerText/mermaidViewer";

/** Inline, labels shrink to fit the column down to this size, in pixels. */
const MIN_LABEL_SIZE = 11;
const MIN_INLINE_SCALE = MIN_LABEL_SIZE / MERMAID_FONT_SIZE;
/** The tallest a diagram shows inline before it shrinks, in rem. */
const MAX_INLINE_HEIGHT_REM = 32;
/** Outside the chat, a diagram renders once its block is this close. */
const RENDER_MARGIN = "800px 0px";

interface MermaidBlockProps {
  /** The diagram's Mermaid source. */
  source: string;
  /** Its closing fence has not arrived: it shows as code. */
  open: boolean;
  /** The answer still streams in. */
  streaming: boolean;
  /** A file name from the fence, shown in place of the language. */
  fileName?: string;
}

/**
 * A ```` ```mermaid ```` fence: while open, code; once closed, the diagram
 * in the same code panel, with a toggle to its source, copy, and a large
 * view. Source that Mermaid cannot show stays code, with a notice.
 */
export const MermaidBlock = memo(function MermaidBlock({
  source,
  open,
  streaming,
  fileName,
}: MermaidBlockProps) {
  const t = useTranslations("chat.messages.mermaidDiagram");
  const theme = useTheme().resolvedTheme === "dark" ? "dark" : "light";
  const observeNearViewport = useOptionalScrollContainer()?.observeNearViewport;
  // A fence that streamed in as code keeps it until its diagram is ready.
  const [streamed] = useState(open);
  // The last finished render. It stays on screen while a new theme renders.
  const [rendered, setRendered] = useState<MermaidRender>();
  const [showCode, setShowCode] = useState(false);
  const [block, setBlock] = useState<HTMLDivElement | null>(null);
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  const [near, setNear] = useState(false);
  const [inlineScale, setInlineScale] = useState(1);
  const image = useRef<HTMLDivElement>(null);
  const modal = useCreateModal();
  const overflows = useOverflow(scroller);
  const cached = open ? undefined : cachedMermaid(source, theme);
  const result = cached ?? rendered;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- IntersectionObserver that tells when the block nears the viewport
  useEffect(() => {
    if (!block || near || cached) return;
    // In the chat, the transcript's own observer knows its scroll box.
    if (observeNearViewport) return observeNearViewport(block, setNear);
    const observer = new IntersectionObserver(
      ([entry]) => setNear(entry?.isIntersecting ?? false),
      { rootMargin: RENDER_MARGIN }
    );
    observer.observe(block);
    return () => observer.disconnect();
  }, [block, near, cached, observeNearViewport]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- renders the diagram with the async Mermaid library once the block is near the viewport
  useEffect(() => {
    if (open || (!near && !cached)) return;
    // A cached render shows already: the request keeps it in the cache.
    const request = renderMermaid(source, theme);
    if (cached) return;
    let live = true;
    void request.then(
      (next) => {
        if (live) setRendered(next);
      },
      (): void => {
        if (live) setRendered({ ok: false, message: "" });
      }
    );
    return () => {
      live = false;
    };
  }, [open, near, cached, source, theme]);

  const diagram = result?.ok ? result.diagram : undefined;
  const label = diagram?.title ?? t("label");
  const toggleLabel = showCode
    ? t("viewToggle.showDiagram")
    : t("viewToggle.showCode");
  const openViewer = () => {
    if (diagram && image.current)
      setInlineScale(
        image.current.getBoundingClientRect().width / diagram.width
      );
    modal.toggle(true);
  };

  return (
    <div ref={setBlock} data-chat-find-ignore={open ? undefined : ""}>
      <CodeBlockBody
        code={source}
        language="mermaid"
        fileName={fileName}
        streaming={streaming}
        controls={
          diagram && (
            <>
              <Button
                icon={showCode ? SvgEye : SvgCode}
                size="2xs"
                prominence="tertiary"
                tooltip={toggleLabel}
                aria-label={toggleLabel}
                onClick={() => setShowCode(!showCode)}
              />
              {!showCode && (
                <Button
                  icon={SvgMaximize2}
                  size="2xs"
                  prominence="tertiary"
                  tooltip={t("expandButton.label")}
                  aria-label={t("expandButton.label")}
                  aria-haspopup="dialog"
                  onClick={openViewer}
                />
              )}
            </>
          )
        }
        notice={
          result?.ok === false && (
            <CodePanel.Content>
              <div role="status">
                <Content
                  icon={SvgAlertCircle}
                  title={t("renderError.title")}
                  description={result.message || undefined}
                  font="secondary-action"
                />
              </div>
            </CodePanel.Content>
          )
        }
        view={
          open || (!result && streamed) ? undefined : !result ? (
            <div
              className="answer-mermaid answer-mermaid-pending"
              style={{
                minHeight: `clamp(5rem, ${source.split("\n").length * 1.5}rem, 20rem)`,
              }}
            >
              <TextLoader font="secondary-body">{t("loading")}</TextLoader>
            </div>
          ) : diagram && !showCode ? (
            <div
              className="answer-mermaid"
              data-overflows={overflows || undefined}
            >
              <div
                ref={setScroller}
                className="answer-mermaid-scroll"
                {...horizontalScrollProps(overflows, t("scrollArea.label"))}
              >
                <div
                  className="answer-mermaid-image"
                  // Fits the column and the height limit, but never below the
                  // smallest readable label; past that the panel scrolls.
                  style={{
                    width: `max(${diagram.width * MIN_INLINE_SCALE}px, min(${diagram.width}px, 100%, ${(MAX_INLINE_HEIGHT_REM * diagram.width) / diagram.height}rem))`,
                  }}
                >
                  <MermaidImage ref={image} diagram={diagram} label={label} />
                  {/* A pointer shortcut to the large view; the Expand button
                    is the control for keyboards and assistive technology. */}
                  <div
                    aria-hidden="true"
                    data-testid="mermaid-open"
                    className="answer-mermaid-open"
                    onClick={openViewer}
                  />
                </div>
              </div>
            </div>
          ) : undefined
        }
      />
      {diagram && (
        <modal.Provider>
          <MermaidViewer
            diagram={diagram}
            label={label}
            inlineScale={inlineScale}
          />
        </modal.Provider>
      )}
    </div>
  );
});
