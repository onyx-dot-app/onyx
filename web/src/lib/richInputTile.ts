import { BADGE_COLORS, badgeTextClass } from "@opal/components/badge/colors";
import type { StatusColor } from "@opal/types";
import type { Mention } from "@/lib/chat/types";

/** Value stored in a tile's `data-tile-type` for `/` and `@` mention tiles. */
export const MENTION_TILE_TYPE = "mention";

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
//   clipboard.tsx (SvgClipboard, viewBox 0 0 16 16)
//   link.tsx (SvgLink, viewBox 0 0 16 16)
//   x.tsx (SvgX, viewBox 0 0 28 28)
// We can't import the React icon components here because paste tiles are
// created as raw DOM nodes inside a contentEditable div (React doesn't
// manage the div's children), so we build the SVGs imperatively.
const CLIPBOARD_PATH =
  "M10.6667 2.66665H12C12.3536 2.66665 12.6927 2.80712 12.9428 3.05717C13.1928 3.30722 13.3333 3.64636 13.3333 3.99998V13.3333C13.3333 13.6869 13.1928 14.0261 12.9428 14.2761C12.6927 14.5262 12.3536 14.6666 12 14.6666H3.99999C3.64637 14.6666 3.30723 14.5262 3.05718 14.2761C2.80713 14.0261 2.66666 13.6869 2.66666 13.3333V3.99998C2.66666 3.64636 2.80713 3.30722 3.05718 3.05717C3.30723 2.80712 3.64637 2.66665 3.99999 2.66665H5.33332M10.6667 2.66665V1.99998C10.6667 1.63179 10.3682 1.33331 9.99999 1.33331H5.99999C5.6318 1.33331 5.33332 1.63179 5.33332 1.99998V2.66665M10.6667 2.66665V3.33331C10.6667 3.7015 10.3682 3.99998 9.99999 3.99998H5.99999C5.6318 3.99998 5.33332 3.7015 5.33332 3.33331V2.66665";

const SPARKLE_PATH =
  "M1.5 8C5.11111 6.91667 6.91667 5.11111 8 1.5C9.08333 5.11111 10.8889 6.91667 14.5 8C10.8889 9.08333 9.08333 10.8889 8 14.5C6.91667 10.8889 5.11111 9.08333 1.5 8Z";

const LINK_PATH =
  "M7 4.40971L8.45903 2.95068C9.06184 2.34787 9.90168 2 10.7542 2C11.6067 2 12.4465 2.34787 13.0493 2.95068C13.6521 3.55349 14 4.39333 14 5.24583C14 6.09832 13.6521 6.93816 13.0493 7.54097L11.5903 9M9 11.5903L7.54097 13.0493C6.93817 13.6521 6.09832 14 5.24583 14C4.38498 14 3.55939 13.658 2.95068 13.0493C2.34197 12.4406 2 11.615 2 10.7542C2 9.89333 2.34197 9.06774 2.95068 8.45903L4.40971 7M6 10L10 6";
const FILE_PATH =
  "M13.3333 5.33337L9.33334 1.33337H4.00001C3.27378 1.33337 2.66667 1.94048 2.66667 2.66671V13.3334C2.66667 14.0596 3.27378 14.6667 4.00001 14.6667H12C12.7262 14.6667 13.3333 14.0596 13.3333 13.3334V5.33337ZM9.33334 1.33337L9.33334 5.33337L13.3333 5.33337M10.6667 8.66671H5.33334M10.6667 11.3334H5.33334M6.66667 6.00004H5.33334";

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

const PASTE_TILE_SPEC: TileSpec = {
  tagColor: "default",
  icon: {
    paths: [CLIPBOARD_PATH],
    viewBox: "0 0 16 16",
    size: 14,
    strokeWidth: 1.5,
    strokeLinecap: "round",
  },
};

// Spec per mention kind; other tiles use the paste spec.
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
  file: {
    tagColor: "info",
    icon: {
      paths: [FILE_PATH],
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
  tile.title =
    content.text.length > TILE_TITLE_MAX_CHARS
      ? content.text.slice(0, TILE_TITLE_MAX_CHARS) + "…"
      : content.text;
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

export interface RichTileConfig extends RichTileText {
  type: string;
  /** Set for mention tiles. Stored as data-mention-type,
   * data-mention-name and, for an integration or a file, data-mention-id. */
  mention?: Mention;
  /** Translated accessible name of the remove button. */
  removeLabel: string;
}

/** The mention a tile that `createRichInputTileNode` made holds, or null. */
export function tileMention(tile: Element): Mention | null {
  const type = tile.getAttribute("data-mention-type");
  const name = tile.getAttribute("data-mention-name");
  if (!name) return null;
  if (type === "skill") return { type, name };
  if (type === "file") {
    const fileId = tile.getAttribute("data-mention-id");
    return fileId ? { type, library_file_id: fileId, name } : null;
  }
  const id = Number(tile.getAttribute("data-mention-id"));
  return type === "integration" && Number.isInteger(id)
    ? { type, integration_id: id, name }
    : null;
}

export function createRichInputTileNode(
  config: RichTileConfig
): HTMLSpanElement {
  const { mention } = config;

  const tile = document.createElement("span");
  tile.contentEditable = "false";
  tile.setAttribute("data-rich-tile", "");
  tile.setAttribute("data-tile-type", config.type);
  if (mention !== undefined) {
    tile.setAttribute("data-mention-type", mention.type);
    tile.setAttribute("data-mention-name", mention.name);
    if (mention.type === "integration")
      tile.setAttribute("data-mention-id", String(mention.integration_id));
    if (mention.type === "file")
      tile.setAttribute("data-mention-id", mention.library_file_id);
  }
  tile.className = "rich-input-tile";
  const spec =
    mention !== undefined ? MENTION_TILE_SPECS[mention.type] : PASTE_TILE_SPEC;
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
  icon.classList.add("rich-input-tile-icon");
  icon.classList.add(...textClass.split(" "));
  tile.appendChild(icon);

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

export function getAdjacentRichTile(
  range: Range,
  direction: "before" | "after"
): HTMLElement | null {
  const { startContainer, startOffset } = range;

  let candidate: Node | null = null;

  if (direction === "before") {
    if (startContainer.nodeType === Node.TEXT_NODE && startOffset === 0) {
      candidate = startContainer.previousSibling;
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
      candidate = startContainer.nextSibling;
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
