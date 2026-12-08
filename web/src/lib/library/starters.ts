import {
  SvgBarChart,
  SvgDocFile,
  SvgGlobe,
  SvgSlidesFile,
  SvgSpreadsheetFile,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { routeWithQuery } from "@/lib/routes";

export const LIBRARY_STARTERS = [
  "doc",
  "slides",
  "sheet",
  "webPage",
  "chart",
] as const;

export type LibraryStarter = (typeof LIBRARY_STARTERS)[number];

interface StarterStyle {
  icon: IconFunctionComponent;
  fill: string;
  stroke: string;
}

/** Each tile's icon and its Onyx theme colour: a pale fill in light mode, a
 * deep one in dark mode, and the strong shade for the icon. */
export const STARTER_STYLES = {
  doc: {
    icon: SvgDocFile,
    fill: "bg-theme-blue-01",
    stroke: "stroke-theme-blue-05",
  },
  slides: {
    icon: SvgSlidesFile,
    fill: "bg-theme-orange-01",
    stroke: "stroke-theme-orange-05",
  },
  sheet: {
    icon: SvgSpreadsheetFile,
    fill: "bg-theme-green-01",
    stroke: "stroke-theme-green-05",
  },
  webPage: {
    icon: SvgGlobe,
    fill: "bg-theme-purple-01",
    stroke: "stroke-theme-purple-05",
  },
  chart: {
    icon: SvgBarChart,
    fill: "bg-theme-red-01",
    stroke: "stroke-theme-red-05",
  },
} satisfies Record<LibraryStarter, StarterStyle>;

/** A new chat with `prompt` in the input, not sent, so the user finishes it. */
export function newChatWithPromptHref(prompt: string): `/app?${string}` {
  return routeWithQuery("/app", {
    [SEARCH_PARAM_NAMES.USER_PROMPT]: prompt,
  });
}
