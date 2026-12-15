"use client";

import { useSettings } from "@/lib/settings/hooks";
import {
  DOCUMENT_THEME_SCOPE,
  ThemeColors,
  ThemeColorsScope,
  themeColorsCss,
  themeColorsOf,
} from "@/lib/settings/themeColors";

interface ThemeColorsStyleProps {
  colors: ThemeColors;
  scope: ThemeColorsScope;
}

export function ThemeColorsStyle({ colors, scope }: ThemeColorsStyleProps) {
  const css = themeColorsCss(colors, scope);
  return css ? <style>{css}</style> : null;
}

interface WorkspaceThemeColorsProps {
  serverColors: ThemeColors;
}

// `serverColors` paints the first render, then the settings fetch takes over
// so a save shows without a reload.
export function WorkspaceThemeColors({
  serverColors,
}: WorkspaceThemeColorsProps) {
  const { enterprise } = useSettings();
  return (
    <ThemeColorsStyle
      colors={enterprise ? themeColorsOf(enterprise) : serverColors}
      scope={DOCUMENT_THEME_SCOPE}
    />
  );
}
