/**
 * The page's current design token values: `token(name)` gives a token's
 * value by name, without `--`, or "" for an unknown token. It reads the
 * document root once, so it sees admin theme changes, the light or dark class
 * and the user's font preference as they are now.
 */
export function readThemeTokens(): (name: string) => string {
  if (typeof document === "undefined") return () => "";
  const style = getComputedStyle(document.documentElement);
  return (name) => style.getPropertyValue(`--${name}`).trim();
}
