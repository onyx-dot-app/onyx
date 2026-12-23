import { useEffect, type RefObject } from "react";
import { renderDocx } from "@/lib/docx/renderDocx";

/** A Word page's width in CSS pixels (8.5in at 96 dpi). */
export const DOCX_PAGE_PX = 816;

/**
 * Renders a Word file into `hostRef`'s shadow root, which keeps the
 * document's styles out of the page. `pageCss` styles the rendered pages.
 */
export function useDocxShadow(
  hostRef: RefObject<HTMLElement | null>,
  buffer: ArrayBuffer,
  pageCss: string,
  onError: () => void
) {
  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    let cancelled = false;
    const root = host.shadowRoot ?? host.attachShadow({ mode: "open" });
    renderDocx(buffer.slice(0))
      .then(({ body, styles }) => {
        if (cancelled) return;
        const pageStyle = document.createElement("style");
        pageStyle.textContent = pageCss;
        root.replaceChildren(styles, pageStyle, body);
      })
      .catch(() => {
        if (!cancelled) onError();
      });
    return () => {
      cancelled = true;
    };
  }, [hostRef, buffer, pageCss, onError]);
}
