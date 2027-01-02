import { renderMermaid } from "@/lib/answerText/mermaid";
import {
  WIDGET_TOKENS,
  paletteTokenName,
  type WidgetTheme,
} from "@onyx-ai/shared/widgets";

declare const window: Window & {
  onyx: {
    theme: WidgetTheme;
    onThemeChange(callback: (theme: WidgetTheme) => void): void;
  };
  drawDiagram: typeof drawDiagram;
};

export function drawDiagram(source: string, onError: () => void) {
  async function draw({ mode, variables }: WidgetTheme) {
    const root = document.documentElement;
    root.classList.toggle("dark", mode === "dark");
    for (const [name, token] of Object.entries(WIDGET_TOKENS)) {
      // SAFETY: Object.entries returns the keys of this local token map.
      const value = variables[name as keyof typeof WIDGET_TOKENS];
      if (value)
        root.style.setProperty("--" + paletteTokenName(token, mode), value);
    }
    const result = await renderMermaid(source, mode);
    if (window.onyx.theme.mode !== mode) return;
    if (!result.ok) throw new Error(result.message);
    const { svg, title, description } = result.diagram;
    document.body.innerHTML = svg;
    const image = document.body.querySelector("svg");
    if (!image) throw new Error("Missing diagram");
    image.removeAttribute("aria-hidden");
    image.setAttribute("role", "img");
    if (title) image.setAttribute("aria-label", title);
    if (description) image.setAttribute("aria-description", description);
  }
  // Browsers can hide unhandled rejections from cross-origin scripts.
  const render = (theme: WidgetTheme) => draw(theme).catch(onError);
  window.onyx.onThemeChange(render);
  return render(window.onyx.theme);
}

window.drawDiagram = drawDiagram;
