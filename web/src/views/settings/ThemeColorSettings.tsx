"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { useDebouncedValue } from "@opal/hooks";
import { InputHorizontal } from "@opal/layouts";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { ThemeColorsStyle } from "@/lib/settings/components";
import {
  DEFAULT_CONTRAST,
  MAX_CONTRAST,
  MIN_CONTRAST,
  STOCK_ACCENT_COLOR,
  STOCK_BASE_COLOR,
  type ThemeColors,
  hexColorOrNull,
  isHexColor,
  mergeThemeColors,
  themeColorsOf,
} from "@/lib/settings/themeColors";
import { PaneSlider } from "@/sections/model-selector/setting-controls";
import ThemeColorInput from "@/sections/theme/ThemeColorInput";
import SettingsSection from "@/views/settings/SettingsSection";

const SAVE_DELAY_MS = 500;

interface ThemeDraft {
  base: string;
  accent: string;
  contrast: number | null;
}

const EMPTY_DRAFT: ThemeDraft = { base: "", accent: "", contrast: null };

function isInvalidColor(value: string): boolean {
  return value !== "" && !isHexColor(value);
}

function colorsOf({ base, accent, contrast }: ThemeDraft): ThemeColors {
  return {
    base: hexColorOrNull(base),
    accent: hexColorOrNull(accent),
    contrast,
  };
}

function draftOf({ base, accent, contrast }: ThemeColors): ThemeDraft {
  return { base: base ?? "", accent: accent ?? "", contrast };
}

function sameColors(a: ThemeColors, b: ThemeColors): boolean {
  return (
    a.base === b.base && a.accent === b.accent && a.contrast === b.contrast
  );
}

interface ThemeColorSettingsProps {
  saved: ThemeColors;
}

export default function ThemeColorSettings({ saved }: ThemeColorSettingsProps) {
  const t = useTranslations("settings.appearance.colors");
  const { updatePreferences } = useUser();
  const workspace = themeColorsOf(useSettings().enterprise);
  const [draft, setDraft] = useState(() => draftOf(saved));
  const pending = useDebouncedValue(draft, SAVE_DELAY_MS);
  // Saves compare with what was sent, not the cached user, so a failed save
  // does not retry by itself. A failure shows the last accepted colors again.
  const sent = useRef(saved);
  const accepted = useRef(saved);
  const latest = useRef({ draft, updatePreferences });
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the committed draft in a ref that the async save and the unmount save read
  useEffect(() => {
    latest.current = { draft, updatePreferences };
  });

  const save = useCallback(async (next: ThemeDraft) => {
    if (isInvalidColor(next.base) || isInvalidColor(next.accent)) return;
    const colors = colorsOf(next);
    if (sameColors(colors, sent.current)) return;
    sent.current = colors;
    const ok = await latest.current.updatePreferences(
      {
        theme_base_color: colors.base,
        theme_accent_color: colors.accent,
        theme_contrast: colors.contrast,
      },
      "/api/user/theme-colors"
    );
    if (ok) {
      accepted.current = colors;
      return;
    }
    // A newer save or edit owns what shows, so revert only this save's colors.
    if (sent.current === colors) sent.current = accepted.current;
    setDraft((current) =>
      sameColors(colorsOf(current), colors)
        ? draftOf(accepted.current)
        : current
    );
  }, []);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the debounced draft to the user preferences API
  useEffect(() => {
    void save(pending);
  }, [pending, save]);
  // Leaving the page before the save delay ends still saves the last change.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- sends the last draft to the user preferences API when the page unmounts
  useEffect(() => () => void save(latest.current.draft), [save]);

  const update = (patch: Partial<ThemeDraft>) =>
    setDraft((current) => ({ ...current, ...patch }));

  return (
    <SettingsSection
      title={t("title")}
      description={t("description")}
      rightChildren={
        <Button
          prominence="secondary"
          disabled={
            draft.base === "" && draft.accent === "" && draft.contrast === null
          }
          onClick={() => setDraft(EMPTY_DRAFT)}
        >
          {t("reset")}
        </Button>
      }
    >
      {/* Shows unsaved values at once. Saves wait until the values stop changing. */}
      <ThemeColorsStyle
        colors={mergeThemeColors(workspace, colorsOf(draft))}
        complete
      />
      <InputHorizontal
        title={t("base.title")}
        description={t("base.description")}
        center
        fillInput
      >
        <ThemeColorInput
          aria-label={t("base.title")}
          placeholder={workspace.base ?? STOCK_BASE_COLOR}
          pickerLabel={t("picker.tooltip")}
          variant={isInvalidColor(draft.base) ? "error" : undefined}
          value={draft.base}
          onValueChange={(base) => update({ base })}
        />
      </InputHorizontal>
      <InputHorizontal
        title={t("accent.title")}
        description={t("accent.description")}
        center
        fillInput
      >
        <ThemeColorInput
          aria-label={t("accent.title")}
          placeholder={workspace.accent ?? STOCK_ACCENT_COLOR}
          pickerLabel={t("picker.tooltip")}
          variant={isInvalidColor(draft.accent) ? "error" : undefined}
          value={draft.accent}
          onValueChange={(accent) => update({ accent })}
        />
      </InputHorizontal>
      <InputHorizontal
        title={t("contrast.title")}
        description={t("contrast.description")}
        center
        fillInput
      >
        <PaneSlider
          value={draft.contrast ?? workspace.contrast ?? DEFAULT_CONTRAST}
          min={MIN_CONTRAST}
          max={MAX_CONTRAST}
          step={1}
          aria-label={t("contrast.title")}
          onValueChange={(contrast) => update({ contrast })}
        />
      </InputHorizontal>
    </SettingsSection>
  );
}
