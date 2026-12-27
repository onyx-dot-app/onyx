"use client";

import { useSettings } from "@/lib/settings/hooks";
import {
  ThemeColors,
  mergeThemeColors,
  themeColorsCss,
  themeColorsOf,
} from "@/lib/settings/themeColors";
import { useUser } from "@/providers/UserProvider";

interface ThemeColorsStyleProps {
  colors: ThemeColors;
  /** Writes stock values for unset fields, to preview over the saved theme. */
  complete?: boolean;
}

export function ThemeColorsStyle({ colors, complete }: ThemeColorsStyleProps) {
  const css = themeColorsCss(colors, complete);
  return css ? <style>{css}</style> : null;
}

interface AppThemeColorsProps {
  serverWorkspaceColors: ThemeColors;
  serverUserColors: ThemeColors;
}

// The server values paint the first render, then the settings and /me fetches
// take over so a save shows without a reload.
export function AppThemeColors({
  serverWorkspaceColors,
  serverUserColors,
}: AppThemeColorsProps) {
  const { enterprise } = useSettings();
  const preferences = useUser().user?.preferences;
  const workspace = enterprise
    ? themeColorsOf(enterprise)
    : serverWorkspaceColors;
  // A cached /me can hold colors from before the admin turned them off.
  const user =
    enterprise && !enterprise.allow_user_theme_colors
      ? themeColorsOf(null)
      : preferences
        ? themeColorsOf(preferences)
        : serverUserColors;
  return <ThemeColorsStyle colors={mergeThemeColors(workspace, user)} />;
}
