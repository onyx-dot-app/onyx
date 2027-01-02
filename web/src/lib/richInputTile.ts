import { BADGE_COLORS, badgeTextClass } from "@opal/components/badge/colors";
import type { StatusColor } from "@opal/types";
import type { Mention, PlacedMention } from "@/lib/chat/types";
import { readContent } from "@/lib/contentEditable";

/** Value stored in a tile's `data-tile-type` for `/` and `@` mention tiles. */
export const MENTION_TILE_TYPE = "mention";

/** Value stored in a tile's `data-tile-type` for pasted text. */
export const PASTE_TILE_TYPE = "paste";

/** The selector of the paste tiles in an input. */
export const PASTE_TILE_SELECTOR = `[data-rich-tile][data-tile-type="${PASTE_TILE_TYPE}"]`;

/** A paste tile in an input and the text that it holds. */
export interface PasteTile {
  element: HTMLElement;
  text: string;
}

/** The paste tiles in `root`, in text order. */
export function pasteTiles(root: HTMLElement): PasteTile[] {
  return Array.from(
    root.querySelectorAll<HTMLElement>(PASTE_TILE_SELECTOR),
    (element) => ({ element, text: element.getAttribute("data-text") ?? "" })
  );
}

/** Whether `el` is a mention rich tile. */
export function isMentionTile(el: Element | null): boolean {
  return el?.getAttribute("data-tile-type") === MENTION_TILE_TYPE;
}

export const PASTE_TILE_THRESHOLD_CHARS = 200;
export const PASTE_TILE_THRESHOLD_LINES = 3;

export function shouldCreatePasteTile(text: string): boolean {
  return (
    text.length > PASTE_TILE_THRESHOLD_CHARS ||
    text.split("\n").length > PASTE_TILE_THRESHOLD_LINES
  );
}

export function getPasteTilePreview(text: string, maxLength = 18): string {
  const firstLine = text.split("\n")[0]?.trim() ?? "";
  if (firstLine.length > maxLength) {
    return firstLine.slice(0, maxLength) + "…";
  }
  return firstLine;
}

export function getPasteTileMeta(text: string): string {
  const lines = text.split("\n");
  if (lines.length > 1) {
    return `${lines.length} lines`;
  }
  return `${text.length} chars`;
}

// Path data mirrored from @opal/icons — keep in sync with:
//   link.tsx (SvgLink, viewBox 0 0 16 16)
//   x.tsx (SvgX, viewBox 0 0 28 28)
// We can't import the React icon components here because paste tiles are
// created as raw DOM nodes inside a contentEditable div (React doesn't
// manage the div's children), so we build the SVGs imperatively.
const SPARKLE_PATH =
  "M1.5 8C5.11111 6.91667 6.91667 5.11111 8 1.5C9.08333 5.11111 10.8889 6.91667 14.5 8C10.8889 9.08333 9.08333 10.8889 8 14.5C6.91667 10.8889 5.11111 9.08333 1.5 8Z";

const LINK_PATH =
  "M7 4.40971L8.45903 2.95068C9.06184 2.34787 9.90168 2 10.7542 2C11.6067 2 12.4465 2.34787 13.0493 2.95068C13.6521 3.55349 14 4.39333 14 5.24583C14 6.09832 13.6521 6.93816 13.0493 7.54097L11.5903 9M9 11.5903L7.54097 13.0493C6.93817 13.6521 6.09832 14 5.24583 14C4.38498 14 3.55939 13.658 2.95068 13.0493C2.34197 12.4406 2 11.615 2 10.7542C2 9.89333 2.34197 9.06774 2.95068 8.45903L4.40971 7M6 10L10 6";

// agent.tsx (SvgAgent, viewBox 0 0 16 16)
const AGENT_PATHS = [
  "M5.5 5H10.5C11.8807 5 13 6.11929 13 7.5V11.5C13 12.8807 11.8807 14 10.5 14H5.5C4.11929 14 3 12.8807 3 11.5V7.5C3 6.11929 4.11929 5 5.5 5Z",
  "M8 5V2.5M6 8.5V10M10 8.5V10M1 9V11M15 9V11",
];

const X_PATH = "M21 7L7 21M7 7L21 21";

interface IconSpec {
  paths: string[];
  viewBox: string;
  size: number;
  strokeWidth: number;
  /** Mirror the source icon's linecap (e.g. SvgSparkle uses "square"). */
  strokeLinecap: "round" | "square";
}

interface TileSpec {
  /** Opal Badge tint sourcing the tile's fill/text colors (single source of truth). */
  tagColor: StatusColor;
  icon: IconSpec;
}

// Spec per mention kind.
const MENTION_TILE_SPECS: Record<Mention["type"], TileSpec> = {
  skill: {
    tagColor: "info",
    icon: {
      paths: [SPARKLE_PATH],
      viewBox: "0 0 16 16",
      size: 14,
      strokeWidth: 1.5,
      strokeLinecap: "square",
    },
  },
  integration: {
    tagColor: "info",
    icon: {
      paths: [LINK_PATH],
      viewBox: "0 0 16 16",
      size: 14,
      strokeWidth: 1.5,
      strokeLinecap: "round",
    },
  },
  agent: {
    tagColor: "info",
    icon: {
      paths: AGENT_PATHS,
      viewBox: "0 0 16 16",
      size: 14,
      strokeWidth: 1.5,
      strokeLinecap: "round",
    },
  },
};

function createSvgIcon(
  paths: string[],
  viewBox: string,
  size: number,
  strokeWidth: number,
  strokeLinecap: "round" | "square" = "round"
): SVGSVGElement {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", viewBox);
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", String(strokeWidth));
  svg.setAttribute("stroke-linecap", strokeLinecap);
  svg.setAttribute("stroke-linejoin", "round");
  for (const path of paths) {
    const pathEl = document.createElementNS(ns, "path");
    pathEl.setAttribute("d", path);
    svg.appendChild(pathEl);
  }
  return svg;
}

const TILE_TITLE_MAX_CHARS = 200;

/** Text-derived content of a tile. */
export interface RichTileText {
  text: string;
  preview: string;
  meta: string;
  /** Translated accessible name of the tile. */
  label: string;
}

export function getPasteTileText(
  text: string,
  formatLabel: (values: { preview: string; meta: string }) => string
): RichTileText {
  const preview = getPasteTilePreview(text);
  const meta = getPasteTileMeta(text);
  return { text, preview, meta, label: formatLabel({ preview, meta }) };
}

/** Writes a tile's text-derived attributes and preview/meta spans. Create and
 * edit both use it so the two cannot drift. */
export function setRichTileText(
  tile: HTMLElement,
  content: RichTileText
): void {
  tile.setAttribute("data-text", content.text);
  // A paste tile shows its text in a popover, not in a native tooltip.
  if (tile.getAttribute("data-tile-type") !== PASTE_TILE_TYPE) {
    tile.title =
      content.text.length > TILE_TITLE_MAX_CHARS
        ? content.text.slice(0, TILE_TITLE_MAX_CHARS) + "…"
        : content.text;
  }
  tile.setAttribute("aria-label", content.label);
  const previewEl = tile.querySelector(".rich-input-tile-preview");
  if (previewEl) {
    previewEl.textContent = content.preview;
  }
  const metaEl = tile.querySelector(".rich-input-tile-meta");
  if (metaEl) {
    metaEl.textContent = content.meta;
  }
}

/** The attribute of an agent tile's icon host: the agent's id. */
export const AGENT_AVATAR_HOST_ATTR = "data-agent-avatar";

export interface RichTileConfig extends RichTileText {
  type: string;
  /** Set for mention tiles. Stored as data-mention-type,
   * data-mention-name and, for an integration or an agent, data-mention-id. */
  mention?: Mention;
  /** Translated accessible name of the remove button. */
  removeLabel: string;
}

/** Shows `warning` on a skill tile, or clears it when null: warning colors,
 * and the warning in the tooltip and the accessible description. */
export function setSkillTileWarning(
  tile: HTMLElement,
  warning: string | null
): void {
  const { tagColor } = MENTION_TILE_SPECS.skill;
  const warned = tile.hasAttribute("data-tile-warning");
  if (warned !== (warning !== null)) {
    const from = warned ? "warning" : tagColor;
    const to = warned ? tagColor : "warning";
    const swap = (part: Element, classes: (color: StatusColor) => string) => {
      part.classList.remove(...classes(from).split(" "));
      part.classList.add(...classes(to).split(" "));
    };
    swap(tile, (color) => BADGE_COLORS[color].bg);
    tile
      .querySelectorAll(".rich-input-tile-icon, .rich-input-tile-preview")
      .forEach((part) => swap(part, badgeTextClass));
  }
  const [title = ""] = tile.title.split("\n");
  tile.title = warning ? `${title}\n${warning}` : title;
  for (const name of ["data-tile-warning", "aria-description"]) {
    if (warning === null) tile.removeAttribute(name);
    else tile.setAttribute(name, warning);
  }
}

/** The mention a tile that `createRichInputTileNode` made holds, or null. */
export function tileMention(tile: Element): Mention | null {
  const type = tile.getAttribute("data-mention-type");
  const name = tile.getAttribute("data-mention-name");
  if (!name) return null;
  if (type === "skill") return { type, name };
  const id = Number(tile.getAttribute("data-mention-id"));
  if (!Number.isInteger(id)) return null;
  if (type === "agent") return { type, persona_id: id, name };
  return type === "integration" ? { type, integration_id: id, name } : null;
}

/** The input's text, and its mention tiles in text order. */
export function readMentions(input: HTMLElement): {
  text: string;
  mentions: PlacedMention[];
} {
  const { text, tiles } = readContent(input);
  const mentions = tiles.flatMap(({ tile, index }): PlacedMention[] => {
    const mention = tileMention(tile);
    return mention ? [{ ...mention, index }] : [];
  });
  return { text, mentions };
}

export function createRichInputTileNode(
  config: RichTileConfig
): HTMLSpanElement {
  const { mention } = config;

  const tile = document.createElement("span");
  tile.setAttribute("contenteditable", "false");
  tile.setAttribute("data-rich-tile", "");
  tile.setAttribute("data-tile-type", config.type);
  if (mention !== undefined) {
    tile.setAttribute("data-mention-type", mention.type);
    tile.setAttribute("data-mention-name", mention.name);
    if (mention.type === "integration")
      tile.setAttribute("data-mention-id", String(mention.integration_id));
    if (mention.type === "agent")
      tile.setAttribute("data-mention-id", String(mention.persona_id));
  }
  // A paste tile is an empty host: `sections/input/PasteTiles.tsx` renders
  // an Opal `Tag` into it.
  if (mention === undefined) {
    tile.className = "rich-input-tile-host";
    setRichTileText(tile, config);
    return tile;
  }
  tile.className = "rich-input-tile";
  const spec = MENTION_TILE_SPECS[mention.type];
  const tagColor = BADGE_COLORS[spec.tagColor];
  const textClass = badgeTextClass(spec.tagColor);
  tile.classList.add(...tagColor.bg.split(" "));

  const icon = createSvgIcon(
    spec.icon.paths,
    spec.icon.viewBox,
    spec.icon.size,
    spec.icon.strokeWidth,
    spec.icon.strokeLinecap
  );
  icon.classList.add(...textClass.split(" "));
  if (mention.type === "agent") {
    // `AgentTileAvatars` renders the agent's avatar here; the icon shows
    // until it does.
    const host = document.createElement("span");
    host.className = "rich-input-tile-icon";
    host.setAttribute(AGENT_AVATAR_HOST_ATTR, String(mention.persona_id));
    host.appendChild(icon);
    tile.appendChild(host);
  } else {
    icon.classList.add("rich-input-tile-icon");
    tile.appendChild(icon);
  }

  const previewSpan = document.createElement("span");
  previewSpan.className = "rich-input-tile-preview";
  previewSpan.classList.add(...textClass.split(" "));
  tile.appendChild(previewSpan);

  // Mention tiles pass an empty meta — only render it when present.
  if (config.meta) {
    const metaSpan = document.createElement("span");
    metaSpan.className = "rich-input-tile-meta";
    metaSpan.classList.add(...textClass.split(" "));
    tile.appendChild(metaSpan);
  }

  const removeBtn = document.createElement("span");
  removeBtn.className = "rich-input-tile-remove";
  removeBtn.setAttribute("data-rich-tile-remove", "");
  removeBtn.setAttribute("role", "button");
  removeBtn.setAttribute("aria-label", config.removeLabel);
  removeBtn.appendChild(createSvgIcon([X_PATH], "0 0 28 28", 10, 2.5));
  tile.appendChild(removeBtn);

  setRichTileText(tile, config);
  return tile;
}

/** The sibling of `node`, or of the mark span (`richInputMarks.ts`) that
 * `node` is at the edge of. */
function siblingPastMark(
  node: Node,
  side: "previousSibling" | "nextSibling"
): Node | null {
  const sibling = node[side];
  if (sibling) return sibling;
  const parent = node.parentElement;
  return parent?.hasAttribute("data-md") ? parent[side] : null;
}

function isRichTile(node: Node | null | undefined): node is HTMLElement {
  return node instanceof HTMLElement && node.hasAttribute("data-rich-tile");
}

/**
 * Moves the selection's focus past the tiles that follow it on its row.
 * Chrome does not move a caret to the line end when the caret is directly
 * before a tile, so the caller moves it past the tiles first and then lets
 * the browser finish the move.
 */
export function moveFocusPastTiles(extend: boolean): void {
  const selection = window.getSelection();
  const node = selection?.focusNode;
  if (!selection || !node || node.nodeType !== Node.ELEMENT_NODE) return;
  let offset = selection.focusOffset;
  let rowTop: number | null = null;
  for (;;) {
    const child = node.childNodes[offset];
    if (!isRichTile(child)) break;
    const { top } = child.getBoundingClientRect();
    // A tile on the next row belongs to another line.
    if (rowTop !== null && Math.abs(top - rowTop) > child.offsetHeight / 2) {
      break;
    }
    rowTop = top;
    offset++;
  }
  if (offset === selection.focusOffset) return;
  if (extend) selection.extend(node, offset);
  else selection.collapse(node, offset);
}

/**
 * Deletes the one character that the caret is next to when that character is
 * the only text between two tiles. Chrome puts a `<br>` in its place, which
 * moves the second tile to a new line. Returns whether it deleted.
 */
export function deleteCharBetweenTiles(backward: boolean): boolean {
  const selection = window.getSelection();
  if (!selection?.isCollapsed) return false;
  const node = selection.focusNode;
  if (!(node instanceof Text) || node.length !== 1) return false;
  if (selection.focusOffset !== (backward ? 1 : 0)) return false;
  const parent = node.parentNode;
  if (!isRichTile(node.previousSibling) || !isRichTile(node.nextSibling)) {
    return false;
  }
  if (!parent) return false;
  const offset = Array.prototype.indexOf.call(parent.childNodes, node);
  node.remove();
  selection.collapse(parent, offset);
  return true;
}

export function getAdjacentRichTile(
  range: Range,
  direction: "before" | "after"
): HTMLElement | null {
  const { startContainer, startOffset } = range;

  let candidate: Node | null = null;

  if (direction === "before") {
    if (startContainer.nodeType === Node.TEXT_NODE && startOffset === 0) {
      candidate = siblingPastMark(startContainer, "previousSibling");
    } else if (
      startContainer.nodeType === Node.ELEMENT_NODE &&
      startOffset > 0
    ) {
      candidate = startContainer.childNodes[startOffset - 1] ?? null;
    }
  } else {
    if (
      startContainer.nodeType === Node.TEXT_NODE &&
      startOffset === (startContainer.textContent?.length ?? 0)
    ) {
      candidate = siblingPastMark(startContainer, "nextSibling");
    } else if (startContainer.nodeType === Node.ELEMENT_NODE) {
      candidate = startContainer.childNodes[startOffset] ?? null;
    }
  }

  if (
    candidate?.nodeType === Node.ELEMENT_NODE &&
    (candidate as HTMLElement).hasAttribute("data-rich-tile")
  ) {
    return candidate as HTMLElement;
  }

  return null;
}
