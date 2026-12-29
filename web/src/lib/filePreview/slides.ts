import { fetchChatFile } from "@/lib/chat/svc";

/** The JSON of `GET /chat/file/{id}?preview=slides`; lengths are EMUs. */
export interface SlideRun {
  text: string;
  size_pt: number;
  bold: boolean;
  italic: boolean;
  underline: boolean;
  color: string | null;
  font: string | null;
}

export interface SlideParagraph {
  runs: SlideRun[];
  align: "left" | "center" | "right" | "justify";
  level: number;
  /** A bullet character, or "#" for a numbered list. */
  bullet: string | null;
  bullet_color: string | null;
  indent_emu: number;
  space_before_pt: number;
  empty_size_pt: number;
}

export interface SlideText {
  paragraphs: SlideParagraph[];
  anchor: "top" | "middle" | "bottom";
  inset_emu: [number, number, number, number];
  wrap: boolean;
  vertical: boolean;
}

interface SlideBox {
  x: number;
  y: number;
  w: number;
  h: number;
  rotation: number;
}

export interface ShapeElement extends SlideBox {
  kind: "shape";
  geometry: "rect" | "roundRect" | "ellipse" | "other";
  fill: string | null;
  line: string | null;
  line_width_emu: number;
  text: SlideText | null;
}

export interface LineElement extends SlideBox {
  kind: "line";
  flip_h: boolean;
  flip_v: boolean;
  color: string | null;
  width_emu: number;
}

export interface PictureElement extends SlideBox {
  kind: "picture";
  media: string;
}

export interface TableCell {
  text: SlideText;
  fill: string | null;
  row_span: number;
  col_span: number;
  spanned: boolean;
}

export interface TableElement extends SlideBox {
  kind: "table";
  col_widths: number[];
  row_heights: number[];
  rows: TableCell[][];
}

export interface ChartSeries {
  name: string;
  values: (number | null)[];
  color: string | null;
}

export interface ChartElement extends SlideBox {
  kind: "chart";
  chart_type: "column" | "bar" | "line" | "pie" | "doughnut" | "area" | "other";
  stacked: boolean;
  title: string | null;
  categories: string[];
  series: ChartSeries[];
  data_labels: boolean;
  legend: boolean;
}

export type SlideElement =
  | ShapeElement
  | LineElement
  | PictureElement
  | TableElement
  | ChartElement;

export interface DeckSlide {
  number: number;
  background: string | null;
  elements: SlideElement[];
}

export interface PptxDeck {
  width_emu: number;
  height_emu: number;
  accents: string[];
  slides: DeckSlide[];
}

export const EMU_PER_PX = 9525;
export const PX_PER_PT = 4 / 3;

/** A .pptx deck's slides. Throws a `FetchError` when it cannot be read. */
export async function loadDeck(
  fileId: string,
  signal?: AbortSignal
): Promise<PptxDeck> {
  const response = await fetchChatFile(fileId, "slides", signal);
  const deck: PptxDeck = await response.json();
  return deck;
}
