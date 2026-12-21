import type { CSSProperties } from "react";
import { EMU_PER_PX, type SlideElement } from "@/lib/filePreview/slides";

// Slide content keeps the deck's own colors in both themes, like paper.
export const DEFAULT_BACKGROUND = "#FFFFFF";
export const DEFAULT_TEXT = "#000000";

export function px(emu: number): number {
  return emu / EMU_PER_PX;
}

/** The element's place on the slide. */
export function boxStyle(el: SlideElement): CSSProperties {
  return {
    position: "absolute",
    left: px(el.x),
    top: px(el.y),
    width: px(el.w),
    height: px(el.h),
    transform: el.rotation ? `rotate(${el.rotation}deg)` : undefined,
  };
}

export function fontFamily(font: string | null): string {
  const fallback = "Calibri, Carlito, Arial, Helvetica, sans-serif";
  return font ? `"${font}", ${fallback}` : fallback;
}
