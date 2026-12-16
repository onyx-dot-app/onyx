"use client";

import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { InputHorizontal, InputVertical, Section, toast } from "@opal/layouts";
import {
  InputSingleSelect,
  InputSwitch,
  SelectButton,
  SelectCard,
  Text,
} from "@opal/components";
import { SvgCheck, SvgMonitor, SvgMoon, SvgSun } from "@opal/icons";
import { useUser } from "@/providers/UserProvider";
import { useAppearancePreferences } from "@/lib/appearance/hooks";
import { useSettings } from "@/lib/settings/hooks";
import { type Locale } from "@/i18n/config";
import { LanguageSelect } from "@/lib/app/components";
import { ThemePreference } from "@/lib/types";
import {
  DEFAULT_APPEARANCE_SETTINGS,
  INTERFACE_FONTS,
  MOTIONS,
  POPUP_DISMISSALS,
  RESPONSE_FONTS,
} from "@/lib/appearance/preferences";
import useScreenSize from "@/hooks/useScreenSize";
import { useSmoothStreaming } from "@/hooks/useSmoothStreaming";
import { useWideChat } from "@/providers/WideChatProvider";
import {
  CHAT_BACKGROUND_OPTIONS,
  CHAT_BACKGROUND_NONE,
} from "@/lib/constants/chatBackgrounds";
import SettingsSection from "@/views/settings/SettingsSection";
import ThemeColorSettings from "@/views/settings/ThemeColorSettings";
import { themeColorsOf } from "@/lib/settings/themeColors";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";

const THEME_OPTIONS = [
  {
    value: ThemePreference.SYSTEM,
    icon: SvgMonitor,
    labelKey: "appearance.colorMode.auto",
  },
  {
    value: ThemePreference.LIGHT,
    icon: SvgSun,
    labelKey: "appearance.colorMode.light",
  },
  {
    value: ThemePreference.DARK,
    icon: SvgMoon,
    labelKey: "appearance.colorMode.dark",
  },
] as const;

/**
 * The appearance preferences shown as a select, with their values. Each one
 * has `title`, `description`, `placeholder` and one key per value under
 * `settings.appearance.<preference>` in the message catalogs.
 */
const APPEARANCE_SELECT_VALUES = {
  transcriptWidth: ["standard", "wide"],
  interfaceFont: INTERFACE_FONTS,
  responseFont: RESPONSE_FONTS,
  motion: MOTIONS,
  popupDismissal: POPUP_DISMISSALS,
} as const;

type AppearanceSelectPreference = keyof typeof APPEARANCE_SELECT_VALUES;
type AppearanceSelectValue<K extends AppearanceSelectPreference> =
  (typeof APPEARANCE_SELECT_VALUES)[K][number];
type AppearanceSelectOptionKey = {
  [K in AppearanceSelectPreference]: `${K}.${AppearanceSelectValue<K>}`;
}[AppearanceSelectPreference];

interface AppearanceSelectProps<K extends AppearanceSelectPreference> {
  preference: K;
  value: AppearanceSelectValue<K>;
  onValueChange: (value: AppearanceSelectValue<K>) => void;
}

/** A settings row with a select for one appearance preference. */
function AppearanceSelect<K extends AppearanceSelectPreference>({
  preference,
  value,
  onValueChange,
}: AppearanceSelectProps<K>) {
  const t = useTranslations("settings.appearance");
  const values: readonly AppearanceSelectValue<K>[] =
    APPEARANCE_SELECT_VALUES[preference];
  const titleKey: `${AppearanceSelectPreference}.title` = `${preference}.title`;
  const descriptionKey: `${AppearanceSelectPreference}.description` = `${preference}.description`;
  const placeholderKey: `${AppearanceSelectPreference}.placeholder` = `${preference}.placeholder`;
  const title = t(titleKey);

  return (
    <InputHorizontal
      title={title}
      description={t(descriptionKey)}
      center
      withLabel
      fillInput
    >
      <InputSingleSelect
        value={value}
        onValueChange={(selected) => {
          const match = values.find((option) => option === selected);
          if (match !== undefined) onValueChange(match);
        }}
        defaultOption={values[0]}
        placeholder={t(placeholderKey)}
        aria-label={title}
        options={values.map((option) => {
          // TypeScript does not tie `option` to `preference`; the pair comes
          // from APPEARANCE_SELECT_VALUES, so the key is one of the union.
          const optionKey =
            `${preference}.${option}` as AppearanceSelectOptionKey;
          return { value: option, title: t(optionKey) };
        })}
      />
    </InputHorizontal>
  );
}

export default function AppearanceSettings() {
  const t = useTranslations("settings");
  const tBg = useTranslations("common.chatBackgrounds");
  const { user, updatePreferences, updateUserLanguage } = useUser();
  const workspaceLanguage: Locale = useSettings().default_language;
  const { theme } = useTheme();
  const { chooseTheme, chooseChatBackground } = useAppearancePreferences();
  const { wideChat, setWideChat } = useWideChat();
  const { isMobile } = useScreenSize();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const {
    enabled: smoothStreamingEnabled,
    setEnabled: setSmoothStreamingEnabled,
  } = useSmoothStreaming();

  const bgLabels = new Map([
    ["none", tBg("none.label")],
    ["clouds", tBg("clouds.label")],
    ["hills", tBg("hills.label")],
    ["plant", tBg("plant.label")],
    ["mountains", tBg("mountains.label")],
    ["night", tBg("night.label")],
  ]);

  const preferences = user?.preferences;
  const interfaceFont =
    preferences?.interface_font ?? DEFAULT_APPEARANCE_SETTINGS.interface_font;
  const responseFont =
    preferences?.response_font ?? DEFAULT_APPEARANCE_SETTINGS.response_font;
  const motion = preferences?.motion ?? DEFAULT_APPEARANCE_SETTINGS.motion;
  const popupDismissal =
    preferences?.popup_dismissal ?? DEFAULT_APPEARANCE_SETTINGS.popup_dismissal;
  const dynamicConversations =
    preferences?.dynamic_conversations ??
    DEFAULT_APPEARANCE_SETTINGS.dynamic_conversations;

  return (
    <Section gap={8}>
      <SettingsSection title={t("appearance.general.title")}>
        <InputHorizontal
          title={t("appearance.colorMode.title")}
          description={t("appearance.colorMode.description")}
          center
        >
          <Section
            flexDirection="row"
            width="fit"
            height="auto"
            gap={0.25}
            data-testid="theme-preference"
          >
            {THEME_OPTIONS.map((option) => {
              const selected = theme === option.value;
              return (
                <SelectButton
                  key={option.value}
                  icon={option.icon}
                  state={selected ? "selected" : "empty"}
                  tooltip={t(option.labelKey)}
                  aria-label={t(option.labelKey)}
                  aria-pressed={selected}
                  onClick={() => {
                    void chooseTheme(option.value);
                  }}
                />
              );
            })}
          </Section>
        </InputHorizontal>

        <InputHorizontal
          title={t("language.displayLanguage.title")}
          description={t("language.displayLanguage.description")}
          center
          withLabel
          fillInput
        >
          <LanguageSelect
            aria-label={t("language.displayLanguage.title")}
            value={user?.preferences?.language ?? null}
            globalDefault={workspaceLanguage}
            onChange={(language) => {
              updateUserLanguage(language).catch(() => {
                toast.error(t("language.toasts.updateFailed"));
              });
            }}
          />
        </InputHorizontal>

        <InputVertical title={t("appearance.chatBackground.title")}>
          <Section
            flexDirection="row"
            justifyContent="start"
            height="fit"
            gap={2}
            wrap
          >
            {CHAT_BACKGROUND_OPTIONS.map((bg) => {
              const currentBackgroundId =
                user?.preferences?.chat_background ?? "none";
              const isSelected = currentBackgroundId === bg.id;
              const isNone = bg.src === CHAT_BACKGROUND_NONE;
              const label = bgLabels.get(bg.id) ?? bg.label;

              return (
                // SelectCard fills its parent, so a fit-width Section sizes
                // each tile to its thumbnail.
                <Section key={bg.id} width="fit" height="fit">
                  <SelectCard
                    padding={0}
                    rounding={2}
                    state={isSelected ? "selected" : "empty"}
                    group="group/background"
                    onClick={() => void chooseChatBackground(bg)}
                    role="button"
                    tabIndex={0}
                    title={label}
                    aria-label={t("appearance.chatBackground.optionAriaLabel", {
                      label,
                      selected: isSelected ? "true" : "false",
                    })}
                  >
                    <div className="relative overflow-hidden rounded-08 w-[5.625rem] h-[4.25rem]">
                      {isNone ? (
                        <Section className="absolute inset-0 bg-background">
                          <Text as="p" font="secondary-body" color="text-02">
                            {t("appearance.chatBackground.none")}
                          </Text>
                        </Section>
                      ) : (
                        <div
                          className="absolute inset-0 bg-cover bg-center transition-transform duration-300 group-hover/background:scale-105"
                          style={{ backgroundImage: `url(${bg.thumbnail})` }}
                        />
                      )}
                      {isSelected && (
                        <div className="absolute top-1.5 end-1.5 rounded-full bg-theme-primary-05 p-[0.1875rem]">
                          <SvgCheck className="block w-2.5 h-2.5 stroke-theme-primary-foreground" />
                        </div>
                      )}
                    </div>
                  </SelectCard>
                </Section>
              );
            })}
          </Section>
        </InputVertical>

        {!isMobile && (
          <AppearanceSelect
            preference="transcriptWidth"
            value={wideChat ? "wide" : "standard"}
            onValueChange={(width) => setWideChat(width === "wide")}
          />
        )}

        <InputHorizontal
          title={t("chats.autoScroll.title")}
          description={t("chats.autoScroll.description")}
          withLabel
        >
          <InputSwitch
            checked={user?.preferences.auto_scroll}
            onCheckedChange={(checked) => {
              void updatePreferences(
                { auto_scroll: checked },
                "/api/auto-scroll"
              );
            }}
          />
        </InputHorizontal>

        <InputHorizontal
          title={t("chats.smoothStreaming.title")}
          description={t("chats.smoothStreaming.description")}
          withLabel
        >
          <InputSwitch
            checked={smoothStreamingEnabled}
            onCheckedChange={setSmoothStreamingEnabled}
          />
        </InputHorizontal>
      </SettingsSection>

      {enterpriseTier && user && (
        <ThemeColorSettings saved={themeColorsOf(user.preferences)} />
      )}

      <SettingsSection title={t("appearance.fonts.title")}>
        <AppearanceSelect
          preference="interfaceFont"
          value={interfaceFont}
          onValueChange={(font) => {
            void updatePreferences(
              { interface_font: font },
              "/api/user/appearance"
            );
          }}
        />

        <AppearanceSelect
          preference="responseFont"
          value={responseFont}
          onValueChange={(font) => {
            void updatePreferences(
              { response_font: font },
              "/api/user/appearance"
            );
          }}
        />
      </SettingsSection>

      <SettingsSection title={t("appearance.accessibility.title")}>
        <AppearanceSelect
          preference="motion"
          value={motion}
          onValueChange={(selected) => {
            void updatePreferences(
              { motion: selected },
              "/api/user/appearance"
            );
          }}
        />

        <AppearanceSelect
          preference="popupDismissal"
          value={popupDismissal}
          onValueChange={(selected) => {
            void updatePreferences(
              { popup_dismissal: selected },
              "/api/user/appearance"
            );
          }}
        />

        <InputHorizontal
          title={t("appearance.dynamicConversations.title")}
          description={t("appearance.dynamicConversations.description")}
          withLabel
        >
          <InputSwitch
            checked={dynamicConversations}
            onCheckedChange={(checked) => {
              void updatePreferences(
                { dynamic_conversations: checked },
                "/api/user/appearance"
              );
            }}
          />
        </InputHorizontal>
      </SettingsSection>
    </Section>
  );
}
