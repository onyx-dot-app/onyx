import { varsDark, varsLight } from "@onyx-ai/shared/native";

/** `--answer-code-surface` for each theme, as `styles.css` sets it. */
export const ANSWER_CODE_SURFACE = {
  light: varsLight["--background-tint-00"] ?? "",
  dark: varsDark["--background-neutral-01"] ?? "",
};

/** The `mermaid` module, with spies in place of `initialize` and `render`. */
export function mermaidModuleMock() {
  return {
    __esModule: true,
    default: { initialize: jest.fn(), render: jest.fn() },
  };
}

/** Set `fail` to make the next load of `dompurify` throw, as a failed chunk load does. */
export const dompurifyLoad = { fail: false };

/** The real `dompurify` module, whose next load fails on `dompurifyLoad.fail`. */
export function dompurifyModuleMock() {
  const actual = jest.requireActual("dompurify");
  return {
    __esModule: true,
    get default() {
      if (dompurifyLoad.fail) {
        dompurifyLoad.fail = false;
        throw new Error("chunk failed to load");
      }
      return actual.default ?? actual;
    },
  };
}

let sourceCount = 0;
/** Mermaid source no other test rendered, so the shared render cache misses. */
export function freshSource(extra = ""): string {
  sourceCount += 1;
  return `flowchart TD\n  A${sourceCount} --> B${extra}`;
}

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
 * (light values for both themes) and constructable style sheets, which
 * jsdom lacks.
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
    ANSWER_CODE_SURFACE.light
  );
}
