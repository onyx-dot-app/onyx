"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { Content, InputHorizontal, Section, toast } from "@opal/layouts";
import {
  CharacterCount,
  Fold,
  InputSingleSelect,
  InputSlider,
  InputSwitch,
  InputTextArea,
  Text,
  Tooltip,
} from "@opal/components";
import { useUser } from "@/providers/UserProvider";
import useUserPersonalization from "@/hooks/useUserPersonalization";
import Memories from "@/sections/settings/Memories";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import { structureValue } from "@/lib/languageModels/utils";
import {
  filterModelConfigurations,
  findDefaultModelDisplayName,
  findLlmOptionById,
  findSavedModelConfigId,
} from "@/lib/languageModels/options";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { useLlmManager } from "@/lib/hooks";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useIsSearchModeAvailable, useSettings } from "@/lib/settings/hooks";
import {
  ALL_REASONING_STOPS,
  REASONING_STOP_LABEL_KEYS,
  UNSET_REASONING_STOP,
  reasoningStopIndex,
} from "@/sections/model-selector/setting-controls";
import SettingsSection from "@/views/settings/SettingsSection";

export default function ChatPreferencesSettings() {
  const t = useTranslations("settings");
  const tInputSelect = useTranslations("common.inputSelect");
  const tModelSelector = useTranslations("chat.modelSelector");
  const { user, updatePreferences, updateUserPersonalization } = useUser();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const searchUiEnabled = useIsSearchModeAvailable();
  const llmManager = useLlmManager();
  const {
    personalizationValues,
    updateUserPreferences,
    toggleUseMemories,
    toggleEnableMemoryTool,
    toggleSearchPastChats,
    handleSavePersonalization,
  } = useUserPersonalization(user, updateUserPersonalization, {
    onError: () => toast.error(t("memory.toasts.saveFailed")),
  });

  const [draftVoicePlaybackSpeed, setDraftVoicePlaybackSpeed] = useState(
    user?.preferences.voice_playback_speed ?? 1
  );

  useEffect(() => {
    setDraftVoicePlaybackSpeed(user?.preferences.voice_playback_speed ?? 1);
  }, [user?.preferences.voice_playback_speed]);

  const settings = useSettings();
  // Hidden until the settings load: the defaults do not know the admin's
  // switch. A response without the field means memory is on.
  const memoryEnabled =
    !settings.isLoading && !settings.error && (settings.memory_enabled ?? true);
  const { defaultText } = useLanguageModels();
  // The user's default as a configuration id; null means the global default.
  // A default whose model is turned off reads as the global default.
  const savedDefaultModel = user?.preferences?.default_model;
  const defaultModelConfigId = savedDefaultModel
    ? findSavedModelConfigId(llmManager.llmProviders, savedDefaultModel)
    : null;
  const userTemperatureDefault = user?.preferences.temperature_default ?? null;
  const userEffortDefault = user?.preferences.reasoning_effort_default ?? null;
  // 0 mirrors the backend GEN_AI_TEMPERATURE fallback an untouched chat
  // actually runs with, so the parked slider never overstates the default.
  const [draftTemperature, setDraftTemperature] = useState(
    userTemperatureDefault ?? 0
  );
  const [draftEffortStop, setDraftEffortStop] = useState(() => {
    const stop = reasoningStopIndex(userEffortDefault);
    return stop >= 0 ? stop : UNSET_REASONING_STOP;
  });

  useEffect(() => {
    if (userTemperatureDefault != null) {
      setDraftTemperature(userTemperatureDefault);
    }
  }, [userTemperatureDefault]);
  useEffect(() => {
    const stop = reasoningStopIndex(userEffortDefault);
    if (stop >= 0) setDraftEffortStop(stop);
  }, [userEffortDefault]);

  return (
    <Section gap={8}>
      {/* The title is 0.75rem above the text area, as a section title is
          above its card: 0.5rem of padding and the 0.25rem gap. The count
          sits at the bottom of the row, 0.25rem above the text area. */}
      <Section gap={1} alignItems="start">
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="end"
          gap={2}
        >
          <Section width="fit" padding={[0, 0, 2, 0]}>
            <Content
              font="main-content-emphasis"
              title={t("personalPreferences.title")}
            />
          </Section>
          <CharacterCount
            value={personalizationValues.user_preferences}
            limit={500}
          />
        </Section>
        <Section gap={1} alignItems="start">
          <InputTextArea
            aria-label={t("personalPreferences.title")}
            placeholder={t("personalPreferences.placeholder")}
            value={personalizationValues.user_preferences}
            onChange={(e) => updateUserPreferences(e.target.value)}
            onBlur={() =>
              void handleSavePersonalization({
                user_preferences: personalizationValues.user_preferences,
              })
            }
            rows={4}
            maxRows={10}
            autoResize
            maxLength={500}
          />
          <Text font="secondary-body" color="text-03" as="p">
            {t("personalPreferences.description", {
              appName: settings.appName,
            })}
          </Text>
        </Section>
      </Section>

      <SettingsSection title={t("modelPreferences.title")}>
        <InputHorizontal
          title={t("chats.defaultModel.title")}
          description={t("chats.defaultModel.description")}
          withLabel
          fillInput
        >
          <SimpleModelSelector
            aria-label={t("chats.defaultModel.title")}
            nullable
            globalDefault={{
              description: findDefaultModelDisplayName(
                llmManager.llmProviders,
                defaultText
              ),
            }}
            providers={filterModelConfigurations(llmManager.llmProviders ?? [])}
            value={defaultModelConfigId}
            grouped={!settings.hide_provider_grouping}
            onChange={(modelConfigurationId) => {
              const opt = findLlmOptionById(
                llmManager.llmProviders,
                modelConfigurationId
              );
              if (modelConfigurationId === null || opt === null) {
                void updatePreferences(
                  { default_model: null },
                  "/api/user/default-model"
                );
                return;
              }
              llmManager.updateCurrentLlm({
                name: opt.name,
                provider: opt.provider,
                modelName: opt.modelName,
                modelConfigurationId,
              });
              void updatePreferences(
                {
                  default_model: structureValue(
                    opt.name,
                    opt.provider,
                    opt.modelName,
                    modelConfigurationId
                  ),
                },
                "/api/user/default-model"
              );
            }}
          />
        </InputHorizontal>

        {(user?.preferences?.temperature_override_enabled ?? true) && (
          <InputHorizontal
            title={t("chats.defaultTemperature.title")}
            description={t("chats.defaultTemperature.description")}
            withLabel
          >
            <Section width={14} height="auto">
              <InputSlider
                aria-label={t("chats.defaultTemperature.title")}
                value={draftTemperature}
                min={0}
                max={2}
                step={0.1}
                onValueChange={setDraftTemperature}
                onValueCommit={(value) => {
                  void updatePreferences(
                    { temperature_default: value },
                    "/api/temperature-default"
                  );
                }}
              />
            </Section>
          </InputHorizontal>
        )}

        {!settings.isLoading &&
          (settings.reasoning_override_enabled ?? true) && (
            <InputHorizontal
              title={t("chats.defaultReasoningLevel.title")}
              description={t("chats.defaultReasoningLevel.description")}
              withLabel
            >
              <Section width={14} height="auto">
                <InputSlider
                  aria-label={t("chats.defaultReasoningLevel.title")}
                  options={ALL_REASONING_STOPS.map((stop) => ({
                    value: stop,
                    label: tModelSelector(REASONING_STOP_LABEL_KEYS[stop]),
                  }))}
                  value={ALL_REASONING_STOPS[draftEffortStop] ?? "medium"}
                  onValueChange={(effort) =>
                    setDraftEffortStop(reasoningStopIndex(effort))
                  }
                  onValueCommit={(effort) => {
                    void updatePreferences(
                      { reasoning_effort_default: effort },
                      "/api/reasoning-effort-default"
                    );
                  }}
                />
              </Section>
            </InputHorizontal>
          )}
      </SettingsSection>

      <SettingsSection title={t("memory.title")}>
        <InputHorizontal
          title={t("memory.searchPastChats.title")}
          description={t("memory.searchPastChats.description", {
            appName: settings.appName,
          })}
          withLabel
        >
          <InputSwitch
            checked={personalizationValues.search_past_chats}
            onCheckedChange={(checked) => {
              toggleSearchPastChats(checked);
              void handleSavePersonalization({
                search_past_chats: checked,
              });
            }}
          />
        </InputHorizontal>
        {/* The admin's memory switch hides the user's memory controls. */}
        {memoryEnabled && (
          <>
            <InputHorizontal
              title={t("memory.referenceStoredMemories.title")}
              description={t("memory.referenceStoredMemories.description", {
                appName: settings.appName,
              })}
              withLabel
            >
              <InputSwitch
                checked={personalizationValues.use_memories}
                onCheckedChange={(checked) => {
                  toggleUseMemories(checked);
                  void handleSavePersonalization({ use_memories: checked });
                }}
              />
            </InputHorizontal>
            {/* One item of the card: the closed fold adds no gap under
                the switch. */}
            <Section gap={0} alignItems="stretch" height="fit">
              <InputHorizontal
                title={t("memory.updateMemories.title")}
                description={t("memory.updateMemories.description", {
                  appName: settings.appName,
                })}
                withLabel
              >
                <InputSwitch
                  checked={personalizationValues.enable_memory_tool}
                  onCheckedChange={(checked) => {
                    toggleEnableMemoryTool(checked);
                    void handleSavePersonalization({
                      enable_memory_tool: checked,
                    });
                  }}
                />
              </InputHorizontal>
              <Fold
                open={
                  personalizationValues.use_memories ||
                  personalizationValues.enable_memory_tool ||
                  personalizationValues.memories.length > 0
                }
              >
                <Section
                  padding={[4, 0, 0, 0]}
                  alignItems="stretch"
                  height="fit"
                >
                  <Memories memories={personalizationValues.memories} />
                </Section>
              </Fold>
            </Section>
          </>
        )}
      </SettingsSection>

      <SettingsSection title={t("interactions.title")}>
        <InputHorizontal
          title={t("chats.sendBehavior.title")}
          description={t("chats.sendBehavior.description")}
          withLabel
        >
          <InputSingleSelect
            placeholder={t("chats.sendBehavior.title")}
            aria-label={t("chats.sendBehavior.title")}
            defaultOption="send"
            value={user?.preferences.interrupt_on_send ? "interrupt" : "send"}
            options={[
              { value: "send", title: t("chats.sendBehavior.afterStep") },
              {
                value: "interrupt",
                title: t("chats.sendBehavior.interrupt"),
              },
            ]}
            onValueChange={(value) => {
              const interruptOnSend = value === "interrupt";
              void updatePreferences(
                { interrupt_on_send: interruptOnSend },
                `/api/interrupt-on-send?interrupt_on_send=${interruptOnSend}`
              );
            }}
          />
        </InputHorizontal>

        <InputHorizontal
          title={t("chats.collapseLargePastes.title")}
          description={t("chats.collapseLargePastes.description")}
          withLabel
        >
          <InputSwitch
            checked={user?.preferences?.paste_as_tile ?? true}
            onCheckedChange={(checked) => {
              void updatePreferences(
                { paste_as_tile: checked },
                `/api/paste-as-tile?paste_as_tile=${checked}`
              );
            }}
          />
        </InputHorizontal>

        {enterpriseTier && (
          <Tooltip
            tooltip={
              searchUiEnabled
                ? undefined
                : t("chats.defaultAppMode.disabledTooltip")
            }
            side="top"
          >
            <InputHorizontal
              title={t("chats.defaultAppMode.title")}
              description={t("chats.defaultAppMode.description")}
              center
              disabled={!searchUiEnabled}
              withLabel
              fillInput
            >
              <InputSingleSelect
                value={user?.preferences.default_app_mode ?? "CHAT"}
                onValueChange={(value) => {
                  // SAFETY: the options are "CHAT" and "SEARCH".
                  const mode = value as "CHAT" | "SEARCH";
                  void updatePreferences(
                    { default_app_mode: mode },
                    "/api/user/default-app-mode"
                  );
                }}
                disabled={!searchUiEnabled}
                defaultOption="CHAT"
                placeholder={tInputSelect("placeholder.fallback")}
                aria-label={t("chats.defaultAppMode.title")}
                options={[
                  {
                    value: "CHAT",
                    title: t("chats.defaultAppMode.chatOption"),
                  },
                  {
                    value: "SEARCH",
                    title: t("chats.defaultAppMode.searchOption"),
                  },
                ]}
              />
            </InputHorizontal>
          </Tooltip>
        )}

        {settings.chrome_browser_available && (
          <InputHorizontal
            title={t("chats.defaultBrowser.title")}
            description={t("chats.defaultBrowser.description")}
            // The choice shows and saves only once the user's preferences load
            disabled={!user}
            center
            withLabel
            fillInput
          >
            <InputSingleSelect
              value={user?.preferences.default_browser ?? "SANDBOX"}
              onValueChange={(value) =>
                void updatePreferences(
                  {
                    default_browser: value === "CHROME" ? "CHROME" : "SANDBOX",
                  },
                  "/api/user/default-browser"
                )
              }
              defaultOption="SANDBOX"
              placeholder={tInputSelect("placeholder.fallback")}
              aria-label={t("chats.defaultBrowser.title")}
              options={[
                {
                  value: "SANDBOX",
                  title: t("chats.defaultBrowser.sandboxOption"),
                },
                {
                  value: "CHROME",
                  title: t("chats.defaultBrowser.chromeOption"),
                },
              ]}
            />
          </InputHorizontal>
        )}
      </SettingsSection>

      <SettingsSection title={t("voice.title")}>
        <InputHorizontal
          title={t("voice.autoSend.title")}
          description={t("voice.autoSend.description")}
          withLabel
        >
          <InputSwitch
            checked={user?.preferences.voice_auto_send ?? false}
            onCheckedChange={(checked) => {
              void updatePreferences(
                { voice_auto_send: checked },
                "/api/voice/settings",
                { auto_send: checked }
              );
            }}
          />
        </InputHorizontal>

        <InputHorizontal
          title={t("voice.autoPlayback.title")}
          description={t("voice.autoPlayback.description")}
          withLabel
        >
          <InputSwitch
            checked={user?.preferences.voice_auto_playback ?? false}
            onCheckedChange={(checked) => {
              void updatePreferences(
                { voice_auto_playback: checked },
                "/api/voice/settings",
                { auto_playback: checked }
              );
            }}
          />
        </InputHorizontal>

        <InputHorizontal
          title={t("voice.playbackSpeed.title")}
          description={t("voice.playbackSpeed.description")}
          withLabel
        >
          <Section width={14} height="auto">
            <InputSlider
              aria-label={t("voice.playbackSpeed.title")}
              value={draftVoicePlaybackSpeed}
              min={0.5}
              max={2}
              step={0.1}
              formatValue={(speed) =>
                t("voice.playbackSpeed.value", { speed: speed.toFixed(1) })
              }
              onValueChange={setDraftVoicePlaybackSpeed}
              onValueCommit={(value) => {
                void updatePreferences(
                  { voice_playback_speed: value },
                  "/api/voice/settings",
                  { playback_speed: value }
                );
              }}
            />
          </Section>
        </InputHorizontal>
      </SettingsSection>
    </Section>
  );
}
