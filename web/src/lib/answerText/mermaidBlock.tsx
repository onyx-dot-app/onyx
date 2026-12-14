"use client";

import {
  memo,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import {
  Button,
  CodePanel,
  Modal,
  Text,
  useCreateModal,
} from "@opal/components";
import {
  SvgAlertCircle,
  SvgCode,
  SvgDownload,
  SvgEye,
  SvgMaximize2,
  SvgZoomIn,
  SvgZoomOut,
} from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import {
  cachedMermaid,
  renderMermaid,
  type MermaidDiagram,
} from "@/lib/answerText/mermaid";

interface MermaidBlockProps {
  /** The diagram's Mermaid source. */
  source: string;
  /**
   * The fence streamed in as code. It stays code until the diagram is
   * ready, so it switches once, with no placeholder in between.
   */
  streamed?: boolean;
}

/**
 * A closed ```` ```mermaid ```` fence: the diagram in a code panel, with a
 * toggle to its source, copy, and a large view. Source that Mermaid cannot
 * render shows as code with a notice.
 */
export const MermaidBlock = memo(function MermaidBlock({
  source,
  streamed = false,
}: MermaidBlockProps) {
  const t = useTranslations("chat.messages.mermaidDiagram");
  const theme = useTheme().resolvedTheme === "dark" ? "dark" : "light";
  // The last finished render. It stays on screen while a new theme renders.
  const [rendered, setRendered] = useState(() => cachedMermaid(source, theme));
  const [showCode, setShowCode] = useState(false);
  const descriptionId = useId();
  const modal = useCreateModal();
  const result = cachedMermaid(source, theme) ?? rendered;

  useEffect(() => {
    const cached = cachedMermaid(source, theme);
    if (cached) {
      setRendered(cached);
      return;
    }
    let live = true;
    void renderMermaid(source, theme).then(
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
  }, [source, theme]);

  const diagram = result?.ok ? result.diagram : undefined;
  const label = diagram?.title ?? t("label");
  const toggleLabel = showCode ? t("showDiagram") : t("showCode");

  return (
    <div data-chat-find-ignore>
      <CodeBlockBody
        code={source}
        language="mermaid"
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
                  onClick={() => modal.toggle(true)}
                />
              )}
            </>
          )
        }
        notice={
          result?.ok === false && (
            <CodePanel.Content>
              <Content
                icon={SvgAlertCircle}
                title={t("renderError.title")}
                description={result.message || undefined}
                font="secondary-action"
              />
            </CodePanel.Content>
          )
        }
        view={
          !result ? (
            streamed ? undefined : (
              <div className="answer-mermaid answer-mermaid-pending">
                <TextLoader font="secondary-body">{t("loading")}</TextLoader>
              </div>
            )
          ) : diagram && !showCode ? (
            <div
              className="answer-mermaid"
              role="img"
              aria-label={label}
              aria-describedby={diagram.description ? descriptionId : undefined}
            >
              <div
                className="answer-mermaid-svg"
                dangerouslySetInnerHTML={{ __html: diagram.svg }}
              />
              {diagram.description && (
                <span id={descriptionId} className="sr-only">
                  {diagram.description}
                </span>
              )}
            </div>
          ) : undefined
        }
      />
      {diagram && (
        <modal.Provider>
          <MermaidViewer
            diagram={diagram}
            label={label}
            open={modal.isOpen}
            onOpenChange={modal.toggle}
          />
        </modal.Provider>
      )}
    </div>
  );
});

interface View {
  scale: number;
  x: number;
  y: number;
}

const MIN_SCALE = 0.1;
const MAX_SCALE = 8;
/** Fit to screen enlarges a small diagram up to this scale. */
const MAX_FIT_SCALE = 2;
const ZOOM_STEP = 1.25;
const FIT_MARGIN = 24;

/** `view` scaled by `factor` about `point`, which stays in place. */
function zoomAt(
  view: View,
  factor: number,
  point: { x: number; y: number }
): View {
  const scale = Math.min(MAX_SCALE, Math.max(MIN_SCALE, view.scale * factor));
  const applied = scale / view.scale;
  return {
    scale,
    x: point.x - (point.x - view.x) * applied,
    y: point.y - (point.y - view.y) * applied,
  };
}

interface MermaidViewerProps {
  diagram: MermaidDiagram;
  label: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * The large view of a diagram: drag to pan; the wheel, a pinch, the
 * buttons or + / - / 0 zoom and fit it.
 */
function MermaidViewer({
  diagram,
  label,
  open,
  onOpenChange,
}: MermaidViewerProps) {
  const t = useTranslations("chat.messages.mermaidDiagram.viewer");
  const [viewport, setViewport] = useState<HTMLDivElement | null>(null);
  const [view, setView] = useState<View>({ scale: 1, x: 0, y: 0 });
  // The last position of each pointer on the diagram.
  const pointers = useRef(new Map<number, { x: number; y: number }>());

  const fit = () => {
    if (!viewport) return;
    const width = viewport.clientWidth;
    const height = viewport.clientHeight;
    const scale = Math.min(
      MAX_FIT_SCALE,
      Math.max(
        MIN_SCALE,
        Math.min(
          (width - 2 * FIT_MARGIN) / diagram.width,
          (height - 2 * FIT_MARGIN) / diagram.height
        )
      )
    );
    setView({
      scale,
      x: (width - diagram.width * scale) / 2,
      y: (height - diagram.height * scale) / 2,
    });
  };
  const zoomBy = (factor: number) =>
    setView((current) =>
      zoomAt(current, factor, {
        x: (viewport?.clientWidth ?? 0) / 2,
        y: (viewport?.clientHeight ?? 0) / 2,
      })
    );

  // Fit once the viewport has its size, before the first paint.
  useLayoutEffect(fit, [viewport]);

  useEffect(() => {
    if (!viewport) return;
    // React's wheel listener is passive, so it cannot keep the page still.
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const box = viewport.getBoundingClientRect();
      // A pinch on a trackpad arrives as a wheel with the Control key.
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.002));
      setView((current) =>
        zoomAt(current, factor, {
          x: event.clientX - box.left,
          y: event.clientY - box.top,
        })
      );
    };
    viewport.addEventListener("wheel", onWheel, { passive: false });
    return () => viewport.removeEventListener("wheel", onWheel);
  }, [viewport]);

  const onPointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const previous = pointers.current.get(event.pointerId);
    if (!previous) return;
    const current = { x: event.clientX, y: event.clientY };
    pointers.current.set(event.pointerId, current);
    const other = [...pointers.current].find(
      ([id]) => id !== event.pointerId
    )?.[1];
    if (!other) {
      setView((view) => ({
        ...view,
        x: view.x + current.x - previous.x,
        y: view.y + current.y - previous.y,
      }));
      return;
    }
    const box = event.currentTarget.getBoundingClientRect();
    const factor =
      Math.hypot(current.x - other.x, current.y - other.y) /
      Math.max(1, Math.hypot(previous.x - other.x, previous.y - other.y));
    setView((view) => {
      const zoomed = zoomAt(view, factor, {
        x: (previous.x + other.x) / 2 - box.left,
        y: (previous.y + other.y) / 2 - box.top,
      });
      return {
        ...zoomed,
        x: zoomed.x + (current.x - previous.x) / 2,
        y: zoomed.y + (current.y - previous.y) / 2,
      };
    });
  };
  const onPointerEnd = (event: React.PointerEvent<HTMLDivElement>) => {
    pointers.current.delete(event.pointerId);
  };

  const downloadHref = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(
    diagram.svg.replace(
      "<svg ",
      `<svg style="background-color: ${diagram.background}" `
    )
  )}`;

  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      <Modal.Content
        width="viewport"
        height="full"
        background="gray"
        onKeyDown={(event) => {
          if (event.ctrlKey || event.metaKey || event.altKey) return;
          if (event.key === "+" || event.key === "=") zoomBy(ZOOM_STEP);
          else if (event.key === "-" || event.key === "_")
            zoomBy(1 / ZOOM_STEP);
          else if (event.key === "0") fit();
          else return;
          event.preventDefault();
        }}
      >
        <Modal.Header title={label} onClose={() => onOpenChange(false)} />
        <Modal.Body padding={0} twoTone={false}>
          <div
            ref={setViewport}
            data-testid="mermaid-viewer"
            className="answer-mermaid-viewer"
            style={{ backgroundColor: diagram.background }}
            onPointerDown={(event) => {
              event.currentTarget.setPointerCapture(event.pointerId);
              pointers.current.set(event.pointerId, {
                x: event.clientX,
                y: event.clientY,
              });
            }}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerEnd}
            onPointerCancel={onPointerEnd}
          >
            <div
              role="img"
              aria-label={label}
              className="answer-mermaid-canvas"
              style={{
                width: diagram.width,
                height: diagram.height,
                transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
              }}
              dangerouslySetInnerHTML={{ __html: diagram.svg }}
            />
          </div>
        </Modal.Body>
        <Modal.Footer>
          <Section flexDirection="row" justifyContent="between" gap={2}>
            <Section flexDirection="row" width="fit" gap={0.5}>
              <Button
                icon={SvgZoomOut}
                size="sm"
                prominence="tertiary"
                tooltip={t("zoomOut")}
                aria-label={t("zoomOut")}
                disabled={view.scale <= MIN_SCALE}
                onClick={() => zoomBy(1 / ZOOM_STEP)}
              />
              <div className="answer-mermaid-zoom" aria-live="polite">
                <Text font="secondary-mono" color="text-03">
                  {t("zoomLevel", { scale: view.scale })}
                </Text>
              </div>
              <Button
                icon={SvgZoomIn}
                size="sm"
                prominence="tertiary"
                tooltip={t("zoomIn")}
                aria-label={t("zoomIn")}
                disabled={view.scale >= MAX_SCALE}
                onClick={() => zoomBy(ZOOM_STEP)}
              />
              <Button size="sm" prominence="tertiary" onClick={fit}>
                {t("fit")}
              </Button>
            </Section>
            <Button
              icon={SvgDownload}
              size="sm"
              prominence="secondary"
              href={downloadHref}
              download="diagram.svg"
            >
              {t("download")}
            </Button>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
