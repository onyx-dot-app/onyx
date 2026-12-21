"use client";

import "@opal/components/diagram-panel/styles.css";
import { useLayoutEffect, useState } from "react";
import {
  CodePanel,
  type CodePanelHeaderProps,
} from "@opal/components/code-panel/components";
import useOverflow from "@opal/hooks/useOverflow";
import { horizontalScrollProps } from "@opal/utils";

interface DiagramPanelProps {
  /** The panel's parts, top to bottom: a header, then the view. */
  children: React.ReactNode;
}

/** The title row of a muted `CodePanel`: the two panels have one top bar. */
type DiagramPanelHeaderProps = CodePanelHeaderProps;

interface DiagramPanelViewProps {
  /** The diagram, or a loader while `pending`. */
  children: React.ReactNode;
  /**
   * Names the view for assistive technology while a wide diagram scrolls
   * sideways, e.g. "Scrollable diagram".
   */
  scrollLabel: string;
  /** The diagram is not ready: the children sit in the view's centre. */
  pending?: boolean;
  /** A CSS length, e.g. to hold a pending view near the diagram's height. */
  minHeight?: string;
}

/**
 * A card for a diagram: the sibling of a muted `CodePanel`, for content that
 * is drawn, not text. It is that card, so a block can show a diagram and then
 * its source in the same panel.
 */
function DiagramPanelRoot({ children }: DiagramPanelProps) {
  return <CodePanel variant="muted">{children}</CodePanel>;
}

/** The title row: an icon, a title, controls, and an optional copy button. */
function DiagramPanelHeader(props: DiagramPanelHeaderProps) {
  return <CodePanel.Header {...props} />;
}

/**
 * The diagram on the panel's well. A diagram wider than the well scrolls
 * sideways, and its end edge fades out until the scroll reaches the end.
 */
function DiagramPanelView({
  children,
  scrollLabel,
  pending = false,
  minHeight,
}: DiagramPanelViewProps) {
  const [scroller, setScroller] = useState<HTMLDivElement | null>(null);
  const overflows = useOverflow(scroller);
  const [atEnd, setAtEnd] = useState(false);
  const measureEnd = (element: HTMLElement) =>
    setAtEnd(
      element.scrollWidth - element.scrollLeft - element.clientWidth <= 1
    );
  // A resize of the well or of the diagram can move the end without a
  // scroll, so a scroll alone does not keep the fade right.
  useLayoutEffect(() => {
    if (!scroller) return;
    measureEnd(scroller);
    const observer = new ResizeObserver(() => measureEnd(scroller));
    observer.observe(scroller);
    for (const child of scroller.children) observer.observe(child);
    return () => observer.disconnect();
  }, [scroller, overflows]);

  return (
    <div
      className="opal-diagram-panel-view"
      data-pending={pending || undefined}
      data-fade={(overflows && !atEnd) || undefined}
    >
      <div
        ref={setScroller}
        className="opal-diagram-panel-scroll"
        style={{ minHeight }}
        onScroll={(event) => measureEnd(event.currentTarget)}
        {...horizontalScrollProps(overflows, scrollLabel)}
      >
        {children}
      </div>
    </div>
  );
}

const DiagramPanel = Object.assign(DiagramPanelRoot, {
  Header: DiagramPanelHeader,
  View: DiagramPanelView,
});

export {
  DiagramPanel,
  type DiagramPanelProps,
  type DiagramPanelHeaderProps,
  type DiagramPanelViewProps,
};
