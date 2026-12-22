import { readThemeTokens } from "@/lib/appearance/themeTokens";

// The last fonts read and their rules. The rules change only when the user
// picks another font, and reading them walks every rule of every sheet.
let fontFaceCache: { fonts: string; rules: string } | null = null;

/**
 * The page's `@font-face` rules for the families of the interface and mono
 * fonts, with absolute URLs, so a visual draws text in the user's fonts. The
 * document's origin serves the font files.
 */
export function readWidgetFontFaces(): string {
  const token = readThemeTokens();
  const fonts = `${token("font-interface")}|${token("font-dm-mono")}|${token("font-ibm-plex-serif")}`;
  if (fontFaceCache?.fonts === fonts) return fontFaceCache.rules;
  const families = new Set(
    fonts
      .split(/[|,]/)
      .map((family) => family.trim().replace(/^["']|["']$/g, ""))
  );
  const rules: string[] = [];
  for (const sheet of Array.from(document.styleSheets)) {
    let sheetRules: CSSRuleList;
    try {
      sheetRules = sheet.cssRules;
    } catch {
      // Another origin's style sheet cannot be read.
      continue;
    }
    for (const rule of Array.from(sheetRules)) {
      if (rule.type !== CSSRule.FONT_FACE_RULE) continue;
      // SAFETY: a rule of the font face type is a CSSFontFaceRule.
      const family = (rule as CSSFontFaceRule).style
        .getPropertyValue("font-family")
        .trim()
        .replace(/^["']|["']$/g, "");
      if (!families.has(family)) continue;
      const base = sheet.href ?? document.baseURI;
      rules.push(
        rule.cssText.replace(
          /url\((["']?)([^"')]+)\1\)/g,
          (_, _quote: string, url: string) =>
            `url("${new URL(url, base).href}")`
        )
      );
    }
  }
  // Style sheets that have not loaded yet give no rules: read them again.
  if (rules.length > 0) fontFaceCache = { fonts, rules: rules.join("") };
  return rules.join("");
}
