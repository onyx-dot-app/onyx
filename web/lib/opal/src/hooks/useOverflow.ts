"use client";

import { useLayoutEffect, useState } from "react";

/**
 * Whether the width of the content is more than the width of the box, by the
 * exact widths. The whole-pixel sizes round: for a box of 185.5px and a text
 * of 185.9px they are equal, and an ellipsis shows.
 */
function cutByLessThanOnePixel(element: HTMLElement): boolean {
  const range = document.createRange();
  // An environment with no layout (jsdom) has no exact widths to read.
  if (typeof range.getBoundingClientRect !== "function") return false;
  range.selectNodeContents(element);
  const style = getComputedStyle(element);
  const room =
    element.getBoundingClientRect().width -
    parseFloat(style.paddingLeft) -
    parseFloat(style.paddingRight) -
    parseFloat(style.borderLeftWidth) -
    parseFloat(style.borderRightWidth);
  return range.getBoundingClientRect().width - room > 0.05;
}

/**
 * A cut adds at least an ellipsis of width or a hidden line of height. Glyphs
 * on a tight line (a `figure-*` font) poke a few pixels past the line box, and
 * sizes round to whole pixels, so smaller excesses of height are not overflow.
 */
export function overflows(element: HTMLElement): boolean {
  const lineHeight = parseFloat(getComputedStyle(element).lineHeight);
  const heightSlack = Number.isNaN(lineHeight) ? 1 : lineHeight / 2;
  const excessWidth = element.scrollWidth - element.clientWidth;
  return (
    excessWidth > 1 ||
    (excessWidth >= 0 && cutByLessThanOnePixel(element)) ||
    element.scrollHeight - element.clientHeight > heightSlack
  );
}

/**
 * Whether `element`'s content overflows its box, as with a title clamped to
 * one line with an ellipsis. Re-measures whenever the element resizes, when
 * its content changes, and when a webfont finishes loading: new text or a late
 * font can widen the content without resizing the clamped box.
 *
 * Takes the element rather than a ref so the caller can hand over one it
 * found after mount (e.g. by querying inside a component it does not own);
 * `null` reads as not overflowing.
 */
export default function useOverflow(element: HTMLElement | null): boolean {
  const [isOverflowing, setIsOverflowing] = useState(false);

  useLayoutEffect(() => {
    if (!element) {
      setIsOverflowing(false);
      return;
    }
    const measure = () => setIsOverflowing(overflows(element));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    const mutations = new MutationObserver(measure);
    mutations.observe(element, {
      childList: true,
      characterData: true,
      subtree: true,
    });
    // Absent without the Font Loading API (e.g. jsdom in tests); the
    // resize observer still measures.
    const fonts: FontFaceSet | undefined = document.fonts;
    fonts?.addEventListener("loadingdone", measure);
    return () => {
      observer.disconnect();
      mutations.disconnect();
      fonts?.removeEventListener("loadingdone", measure);
    };
  }, [element]);

  return isOverflowing;
}
