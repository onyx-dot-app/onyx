"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { InputHorizontal, Section, toast } from "@opal/layouts";
import {
  InputSingleSelect,
  InputSwitch,
  InputTextArea,
  Text,
  Tooltip,
} from "@opal/components";
import { useUser } from "@/providers/UserProvider";
import useUserPersonalization from "@/hooks/useUserPersonalization";
import CharacterCount from "@/refresh-components/CharacterCount";
import Memories from "@/sections/settings/Memories";
import { SimpleModelSelector } from "@/lib/languageModels/components";
import { structureValue } from "@/lib/languageModels/utils";
import {
  filterModelConfigurations,
  findDefaultModelDisplayName,
  findLlmOptionById,
  findModelConfigId,
} from "@/lib/languageModels/options";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { useLlmManager } from "@/lib/hooks";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useIsSearchModeAvailable, useSettings } from "@/lib/settings/hooks";
import {
  ALL_REASONING_STOPS,
  PaneSlider,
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
  const businessTier = useTierAtLeast(Tier.BUSINESS);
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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- updates the speed draft when saved preferences refresh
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
  const defaultModelConfigId = user?.preferences?.default_model
    ? findModelConfigId(
        llmManager.llmProviders,
        llmManager.currentLlm.provider,
        llmManager.currentLlm.modelName
      )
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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- updates the temperature draft when a saved default arrives
  useEffect(() => {
    if (userTemperatureDefault != null) {
      setDraftTemperature(userTemperatureDefault);
    }
  }, [userTemperatureDefault]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- updates the reasoning draft when a saved default arrives
  useEffect(() => {
    const stop = reasoningStopIndex(userEffortDefault);
    if (stop >= 0) setDraftEffortStop(stop);
  }, [userEffortDefault]);

  return (
    <Section gap={8}>
      <SettingsSection title={t("personalPreferences.title")}>
        <Section gap={1} alignItems="start">
          <Text font="secondary-body" color="text-03" as="p">
            {t("personalPreferences.description", {
              appName: settings.appName,
            })}
          </Text>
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
          <CharacterCount
            value={personalizationValues.user_preferences || ""}
            limit={500}
          />
        </Section>
      </SettingsSection>

      <SettingsSection title={t("modelPreferences.title")}>
        <InputHorizontal
          title={t("chats.defaultModel.title")}
          description={t("chats.defaultModel.description", {
            appName: settings.appName,
          })}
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
            providers={filterModelConfigurations(
              llmManager.llmProviders ?? [],
              { keep: defaultModelConfigId }
            )}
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
            <Section flexDirection="row" width="fit" height="auto" gap={3}>
              <Section width={8} height="auto">
                <PaneSlider
                  compact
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
              <Section width={4} height="auto" alignItems="end">
                <Text
                  as="p"
                  font="secondary-mono"
                  color="text-04"
                  wordWrap="whitespace-nowrap"
                >
                  {draftTemperature.toFixed(1)}
                </Text>
              </Section>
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
              <Section flexDirection="row" width="fit" height="auto" gap={3}>
                <Section width={8} height="auto">
                  <PaneSlider
                    compact
                    value={draftEffortStop}
                    min={0}
                    max={ALL_REASONING_STOPS.length - 1}
                    step={1}
                    onValueChange={setDraftEffortStop}
                    onValueCommit={(value) => {
                      void updatePreferences(
                        {
                          reasoning_effort_default:
                            ALL_REASONING_STOPS[value] ?? null,
                        },
                        "/api/reasoning-effort-default"
                      );
                    }}
                  />
                </Section>
                <Section width={4} height="auto" alignItems="end">
                  <Text
                    as="p"
                    font="secondary-mono"
                    color="text-04"
                    wordWrap="whitespace-nowrap"
                  >
                    {tModelSelector(
                      REASONING_STOP_LABEL_KEYS[
                        ALL_REASONING_STOPS[draftEffortStop] ?? "medium"
                      ]
                    )}
                  </Text>
                </Section>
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
          </>
        )}

        {memoryEnabled &&
          (personalizationValues.use_memories ||
            personalizationValues.enable_memory_tool ||
            personalizationValues.memories.length > 0) && (
            <Memories memories={personalizationValues.memories} />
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

        {businessTier && (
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
          <Section flexDirection="row" width="fit" height="auto" gap={3}>
            <Section width={8} height="auto">
              <PaneSlider
                compact
                value={draftVoicePlaybackSpeed}
                min={0.5}
                max={2}
                step={0.1}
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
            <Section width={4} height="auto" alignItems="end">
              <Text
                as="p"
                font="secondary-mono"
                color="text-04"
                wordWrap="whitespace-nowrap"
              >
                {t("voice.playbackSpeed.value", {
                  speed: draftVoicePlaybackSpeed.toFixed(1),
                })}
              </Text>
            </Section>
          </Section>
        </InputHorizontal>
      </SettingsSection>
    </Section>
  );
}
