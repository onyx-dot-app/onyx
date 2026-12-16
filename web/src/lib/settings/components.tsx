"use client";

import { useSettings } from "@/lib/settings/hooks";
import {
  ThemeColors,
  themeColorsCss,
  themeColorsOf,
} from "@/lib/settings/themeColors";

interface ThemeColorsStyleProps {
  colors: ThemeColors;
  /** Writes stock values for unset fields, to preview over the saved theme. */
  complete?: boolean;
}

export function ThemeColorsStyle({ colors, complete }: ThemeColorsStyleProps) {
  const css = themeColorsCss(colors, complete);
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
    />
  );
}
