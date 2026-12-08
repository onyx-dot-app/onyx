"use client";

import { IconLoader } from "@opal/loaders";
import { useCallback, useEffect } from "react";
import { useTranslations } from "next-intl";
import { SvgPlayCircle, SvgStop } from "@opal/icons";
import { Button } from "@opal/components";
import { useVoicePlayback } from "@/hooks/useVoicePlayback";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { toast } from "@opal/layouts";

interface TTSButtonProps {
  getText: () => string;
  voice?: string;
  speed?: number;
}

function TTSButton({ getText, voice, speed }: TTSButtonProps) {
  const t = useTranslations("chat.messages");
  const { isPlaying, isLoading, error, play, pause, stop } = useVoicePlayback();
  const { isTTSPlaying, isTTSLoading, isAwaitingAutoPlaybackStart, stopTTS } =
    useVoiceMode();

  const isGlobalTTSActive =
    isTTSPlaying || isTTSLoading || isAwaitingAutoPlaybackStart;
  const isButtonPlaying = isGlobalTTSActive || isPlaying;
  const isButtonLoading = !isGlobalTTSActive && isLoading;

  const handleClick = useCallback(async () => {
    if (isGlobalTTSActive) {
      stopTTS({ manual: true });
      stop();
    } else if (isPlaying) {
      pause();
    } else if (isButtonLoading) {
      stop();
    } else {
      try {
        // Ensure no voice-mode stream is active before starting manual playback.
        stopTTS();
        await play(getText(), voice, speed);
      } catch (err) {
        console.error("TTS playback failed:", err);
        toast.error(t("tts.playbackError.toast"));
      }
    }
  }, [
    isGlobalTTSActive,
    isPlaying,
    isButtonLoading,
    getText,
    voice,
    speed,
    play,
    pause,
    stop,
    stopTTS,
    t,
  ]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- shows a toast for each error that the voice playback hook reports
  useEffect(() => {
    if (error) {
      toast.error(error);
    }
  }, [error]);

  const icon = isButtonLoading
    ? IconLoader
    : isButtonPlaying
      ? SvgStop
      : SvgPlayCircle;

  const tooltip = isButtonPlaying
    ? t("tts.stopButton.tooltip")
    : isButtonLoading
      ? t("tts.loadingButton.tooltip")
      : t("tts.playButton.tooltip");

  return (
    <Button
      icon={icon}
      onClick={handleClick}
      // A red stop while it plays.
      variant={isButtonPlaying ? "danger" : "default"}
      prominence="tertiary"
      size="sm"
      tooltip={tooltip}
      data-testid="AgentMessage/tts-button"
    />
  );
}

export default TTSButton;
