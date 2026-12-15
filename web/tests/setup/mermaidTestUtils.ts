import { varsLight } from "@onyx-ai/shared/native";

/** The rules of `css`, parsed by jsdom's CSSOM. */
export function parseCssRules(css: string): CSSRule[] {
  const style = document.createElement("style");
  style.textContent = css;
  document.head.append(style);
  const rules = Array.from(style.sheet?.cssRules ?? []);
  style.remove();
  return rules;
}

/**
 * Gives jsdom what Mermaid rendering reads from the page: the design tokens
 * (`tokens.css` and `--answer-code-surface` from `styles.css`, light values
 * for both themes) and constructable style sheets, which jsdom lacks.
 */
export function setUpMermaidPage(): void {
  global.CSSStyleSheet = class {
    cssRules: CSSRule[] = [];
    replaceSync(text: string) {
      this.cssRules = parseCssRules(text);
    }
  } as unknown as typeof CSSStyleSheet;
  for (const [name, value] of Object.entries(varsLight))
    document.documentElement.style.setProperty(name, value);
  document.documentElement.style.setProperty(
    "--answer-code-surface",
    varsLight["--background-tint-00"] ?? ""
  );
}
