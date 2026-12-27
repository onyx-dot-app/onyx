import type { Element, Root } from "hast";
import type { PluggableList } from "unified";
import rehypeKatex from "rehype-katex";
import { rehypeDirection } from "@/lib/rehypeDirection";

export const DISPLAY_MATH_TAG = "onyx-display-math";

/** Route only the display wrapper to React. A single equation can contain thousands of spans. */
function rehypeDisplayMath() {
  function tagDisplayMath(parent: Root | Element) {
    for (const child of parent.children) {
      if (child.type !== "element") continue;
      const classes = child.properties.className;
      if (Array.isArray(classes) && classes.includes("katex-display")) {
        child.tagName = DISPLAY_MATH_TAG;
      } else if (!(Array.isArray(classes) && classes.includes("katex"))) {
        tagDisplayMath(child);
      }
    }
  }
  return tagDisplayMath;
}

export const ANSWER_REHYPE_PLUGINS: PluggableList = [
  rehypeKatex,
  rehypeDirection,
  rehypeDisplayMath,
];
