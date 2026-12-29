/**
 * Rehype plug-in for the Markdown viewer: marks the rendered blocks whose
 * source lines a change list names. It reads only the numbers of
 * `LineMarks` and the positions that the parser gave. It adds classes (a
 * tint and a bar at the start edge) and elements that take no space, and
 * it gives each block after an added element the top margin that the prose
 * styles gave it before.
 */
import type { Element, Root } from "hast";
import { MAX_MARKS, type LineMarks } from "@/lib/library/live/highlight";

export const CHANGE_ATTRIBUTE = "data-library-change";

// The bar at the start edge: out of the flow, so the block keeps its size.
const BAR_CLASSES = [
  "relative",
  "before:absolute",
  "before:inset-y-0",
  "before:-start-3",
  "before:w-1",
  "before:rounded-full",
] as const;

const MARK_CLASSES = {
  // The shadow paints the color past the block's edge, with no change of size.
  added: [
    "rounded-04",
    "bg-status-success-00",
    "shadow-[0_0_0_0.375rem_var(--status-success-00)]",
    ...BAR_CLASSES,
    "before:bg-status-success-05",
  ],
  changed: [
    "rounded-04",
    "bg-status-info-00",
    "shadow-[0_0_0_0.375rem_var(--status-info-00)]",
    ...BAR_CLASSES,
    "before:bg-status-info-05",
  ],
} as const;
// An empty block: the margins of its neighbors collapse through it.
const REMOVED_CLASSES = ["relative", "h-0"];
const REMOVED_LINE_CLASSES = [
  "absolute",
  "inset-x-0",
  "-top-0.5",
  "h-1",
  "rounded-full",
  "bg-status-error-02",
];

export interface ChangeMarksOptions {
  marks: LineMarks;
  /** Text for a screen reader: before a marked block, and at removed text. */
  labels: Record<MarkKind | "removed", string>;
}

type MarkKind = keyof typeof MARK_CLASSES;

// The prose styles set `margin-top: 0` on the element after these.
const RESETS_NEXT_MARGIN: ReadonlySet<string> = new Set([
  "h2",
  "h3",
  "h4",
  "hr",
]);

function kindOf(node: Element, marks: LineMarks): MarkKind | null {
  const { position } = node;
  if (!position) return null;
  let kind: MarkKind | null = null;
  for (const range of marks.lines) {
    if (range.first > position.end.line || range.last < position.start.line)
      continue;
    if (range.kind === "changed") return "changed";
    kind = "added";
  }
  return kind;
}

function addClasses(node: Element, classes: readonly string[]) {
  const own = node.properties.className;
  const current = Array.isArray(own) ? own : own ? [String(own)] : [];
  node.properties.className = [...current, ...classes];
}

function elementsOf(node: Root): Element[] {
  return node.children.filter(
    (child): child is Element => child.type === "element"
  );
}

function screenReaderText(label: string): Element {
  return {
    type: "element",
    tagName: "span",
    properties: { className: ["sr-only"] },
    children: [{ type: "text", value: label }],
  };
}

function removedMarker(label: string): Element {
  return {
    type: "element",
    tagName: "div",
    properties: { className: REMOVED_CLASSES, [CHANGE_ATTRIBUTE]: "removed" },
    children: [
      {
        type: "element",
        tagName: "span",
        properties: { className: REMOVED_LINE_CLASSES, ariaHidden: "true" },
        children: [],
      },
      screenReaderText(label),
    ],
  };
}

/**
 * Marks each top-level block that an added or changed range of lines
 * touches, at most `MAX_MARKS`, with a screen-reader label before it. A
 * server unit is a whole block, so a list or a table is marked whole. Puts
 * a marker before the first block that ends at or after each place of
 * removed text (before a whole list for a place inside it), or after the
 * last block.
 */
export function rehypeChangeMarks({ marks, labels }: ChangeMarksOptions) {
  return (tree: Root) => {
    // A node that the parser did not make (the footnotes) has no position.
    const blocks = elementsOf(tree).filter((node) => node.position);
    const added = new Set<Element>();
    const insert = (at: number, node: Element) => {
      tree.children.splice(at, 0, node);
      added.add(node);
    };

    const places = new Set(
      marks.removedBefore.map(
        (line) =>
          blocks.find((node) => (node.position?.end.line ?? 0) >= line) ?? null
      )
    );
    const lastBlock = blocks.at(-1);
    for (const place of places) {
      const at = place
        ? tree.children.indexOf(place)
        : lastBlock
          ? tree.children.indexOf(lastBlock) + 1
          : tree.children.length;
      insert(at, removedMarker(labels.removed));
    }

    let left = MAX_MARKS;
    for (const block of blocks) {
      const kind = left > 0 ? kindOf(block, marks) : null;
      if (!kind) continue;
      left -= 1;
      // `pre` keeps its tag, so the keys of the code blocks stay.
      addClasses(block, MARK_CLASSES[kind]);
      block.properties[CHANGE_ATTRIBUTE] = kind;
      insert(tree.children.indexOf(block), screenReaderText(labels[kind]));
    }

    // An added element takes the place of the one before it in the rules
    // `> :first-child`, `h2 + *` and `> :last-child`. Important, as the
    // unlayered `.document-text` margins beat a plain utility.
    const elements = elementsOf(tree);
    let before: Element | undefined;
    for (const [index, node] of elements.entries()) {
      if (added.has(node)) continue;
      const previous = elements[index - 1];
      if (
        previous &&
        added.has(previous) &&
        (!before || RESETS_NEXT_MARGIN.has(before.tagName))
      )
        addClasses(node, ["mt-0!"]);
      before = node;
    }
    const last = elements.at(-1);
    if (last && added.has(last) && before) addClasses(before, ["mb-0!"]);
  };
}
