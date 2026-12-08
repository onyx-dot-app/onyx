"use client";

import { IconLoader } from "@opal/loaders";
import { useCallback, useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { SvgMicrophone, SvgStop } from "@opal/icons";
import type { IconProps } from "@opal/types";
import { useVoiceRecorder } from "@/hooks/useVoiceRecorder";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { toast } from "@opal/layouts";
import { ChatState } from "@/app/app/types";

interface MicrophoneButtonProps {
  onTranscription: (text: string) => void;
  disabled?: boolean;
  autoSend?: boolean;
  /** Called with transcribed text when autoSend is enabled */
  onAutoSend?: (text: string) => void;
  /**
   * Internal prop: auto-start listening when TTS finishes or chat response completes.
   * Tied to voice_auto_playback user preference.
   * Enables conversation flow: speak → AI responds → auto-listen again.
   * Note: autoSend is separate - it controls whether message auto-submits after recording.
   */
  autoListen?: boolean;
  /** Current chat state - used to detect when response streaming finishes */
  chatState?: ChatState;
  /** Called when recording state changes */
  onRecordingChange?: (isRecording: boolean) => void;
  /** Ref to expose stop recording function to parent */
  stopRecordingRef?: React.MutableRefObject<
    (() => Promise<string | null>) | null
  >;
  /** Called when recording starts */
  onRecordingStart?: () => void;
  /** Existing message text to prepend to transcription (append mode) */
  currentMessage?: string;
  /** Called with current microphone audio level (0-1) for waveform visualization */
  onAudioLevel?: (level: number) => void;
  /** Whether current chat is a new session (used to reset auto-listen arming) */
  isNewSession?: boolean;
}

/** Stop, in the recording waveform's orange: the button's own icon color
 *  is a class, so an inline color wins. */
function SvgStopRecording(props: IconProps) {
  return (
    <SvgStop
      {...props}
      style={{ ...props.style, color: "var(--theme-orange-05)" }}
    />
  );
}

function MicrophoneButton({
  onTranscription,
  disabled = false,
  autoSend = false,
  onAutoSend,
  autoListen = false,
  chatState,
  onRecordingChange,
  stopRecordingRef,
  onRecordingStart,
  currentMessage = "",
  onAudioLevel,
  isNewSession = false,
}: MicrophoneButtonProps) {
  const t = useTranslations("chat.input");
  const {
    isTTSPlaying,
    isTTSLoading,
    isAwaitingAutoPlaybackStart,
    manualStopCount,
  } = useVoiceMode();

  const wasTTSActuallyPlayingRef = useRef(false);
  const manualStopRequestedRef = useRef(false);
  const lastHandledManualStopCountRef = useRef(manualStopCount);
  const autoListenCooldownTimerRef = useRef<NodeJS.Timeout | null>(null);
  const hasManualRecordStartRef = useRef(false);
  // Prevent late transcript events from repopulating input after auto-send.
  const suppressTranscriptUpdatesRef = useRef(false);
  const messagePrefixRef = useRef("");
  const currentMessageRef = useRef(currentMessage);
  const translationRef = useRef(t);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- refreshes the composer text and translations read by the microphone cooldown timer
  useEffect(() => {
    currentMessageRef.current = currentMessage;
    translationRef.current = t;
  }, [currentMessage, t]);

  const withPrefix = useCallback((text: string) => {
    const prefix = messagePrefixRef.current;
    if (!prefix) return text;
    return prefix + (prefix.endsWith(" ") ? "" : " ") + text;
  }, []);

  const handleFinalTranscript = useCallback(
    (text: string) => {
      const combined = withPrefix(text);
      if (!suppressTranscriptUpdatesRef.current) {
        onTranscription(combined);
      }
      const isManualStop = manualStopRequestedRef.current;
      // Only auto-send if chat is ready for input (not streaming)
      if (!isManualStop && autoSend && onAutoSend && chatState === "input") {
        suppressTranscriptUpdatesRef.current = true;
        onAutoSend(combined);
        // Clear prefix after send to prevent stale text in next auto-listen cycle
        messagePrefixRef.current = "";
      }
    },
    [onTranscription, autoSend, onAutoSend, chatState, withPrefix]
  );

  const {
    isRecording,
    isStarting,
    isProcessing,
    error,
    liveTranscript,
    audioLevel,
    startRecording,
    stopRecording,
  } = useVoiceRecorder({
    onFinalTranscript: handleFinalTranscript,
    autoStopOnSilence: autoSend,
  });

  // Expose stopRecording to parent
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes stopRecording on the parent's imperative ref
  useEffect(() => {
    if (stopRecordingRef) {
      stopRecordingRef.current = stopRecording;
    }
  }, [stopRecording, stopRecordingRef]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- forwards the voice recorder's audio level to the parent waveform
  useEffect(() => {
    onAudioLevel?.(audioLevel);
  }, [audioLevel, onAudioLevel]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports the voice recorder's recording state to the parent
  useEffect(() => {
    onRecordingChange?.(isRecording);
  }, [isRecording, onRecordingChange]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- pushes the speech recognizer's live transcript into the message input
  useEffect(() => {
    if (
      isRecording &&
      liveTranscript &&
      !suppressTranscriptUpdatesRef.current
    ) {
      onTranscription(withPrefix(liveTranscript));
    }
  }, [isRecording, liveTranscript, onTranscription, withPrefix]);

  const handleClick = useCallback(async () => {
    if (isRecording) {
      manualStopRequestedRef.current = true;
      try {
        const finalTranscript = await stopRecording();
        if (finalTranscript) {
          const combined = withPrefix(finalTranscript);
          onTranscription(combined);
          if (
            autoSend &&
            onAutoSend &&
            chatState === "input" &&
            combined.trim()
          ) {
            onAutoSend(combined);
          }
        }
        messagePrefixRef.current = "";
      } finally {
        manualStopRequestedRef.current = false;
      }
    } else {
      try {
        // Snapshot existing text so transcription can append to it
        suppressTranscriptUpdatesRef.current = false;
        messagePrefixRef.current = currentMessage;
        onRecordingStart?.();
        await startRecording();
        // Arm auto-listen only after first manual mic start in this session.
        hasManualRecordStartRef.current = true;
      } catch (err) {
        console.error("Microphone access failed:", err);
        toast.error(t("microphoneButton.accessError.toast"));
      }
    }
  }, [
    isRecording,
    startRecording,
    stopRecording,
    onRecordingStart,
    onTranscription,
    autoSend,
    onAutoSend,
    chatState,
    currentMessage,
    withPrefix,
    t,
  ]);

  // Auto-start listening shortly after TTS finishes (only if autoListen is enabled).
  // Small cooldown reduces playback bleed being re-captured by the microphone.
  // IMPORTANT: Only trigger auto-listen if TTS was actually playing audio,
  // not just loading. This prevents auto-listen from triggering when TTS fails.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- starts or cancels the microphone cooldown timer when voice playback changes
  useEffect(() => {
    if (autoListenCooldownTimerRef.current) {
      clearTimeout(autoListenCooldownTimerRef.current);
      autoListenCooldownTimerRef.current = null;
    }

    const stoppedManually =
      manualStopCount !== lastHandledManualStopCountRef.current;

    // Only trigger auto-listen if TTS was actually playing (not just loading)
    if (
      wasTTSActuallyPlayingRef.current &&
      !isTTSPlaying &&
      !isTTSLoading &&
      !isAwaitingAutoPlaybackStart &&
      autoListen &&
      hasManualRecordStartRef.current &&
      !disabled &&
      !isRecording &&
      !stoppedManually
    ) {
      autoListenCooldownTimerRef.current = setTimeout(() => {
        autoListenCooldownTimerRef.current = null;
        if (
          !autoListen ||
          disabled ||
          isRecording ||
          isTTSPlaying ||
          isTTSLoading ||
          isAwaitingAutoPlaybackStart
        ) {
          return;
        }
        messagePrefixRef.current = currentMessageRef.current;
        startRecording().catch((err) => {
          console.error("Auto-start microphone failed:", err);
          toast.error(
            translationRef.current("microphoneButton.autoStartError.toast")
          );
        });
      }, 400);
    }

    if (stoppedManually) {
      lastHandledManualStopCountRef.current = manualStopCount;
    }

    // Only track actual playback - not loading states
    // This ensures auto-listen only triggers after audio actually played
    if (isTTSPlaying) {
      wasTTSActuallyPlayingRef.current = true;
    } else if (!isTTSPlaying && !isTTSLoading && !isAwaitingAutoPlaybackStart) {
      wasTTSActuallyPlayingRef.current = false;
    }
  }, [
    isTTSPlaying,
    isTTSLoading,
    isAwaitingAutoPlaybackStart,
    autoListen,
    disabled,
    isRecording,
    startRecording,
    manualStopCount,
  ]);

  // New sessions must start with an explicit manual mic press.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the auto-listen and transcript flags that the recorder callbacks read when a new session starts
  useEffect(() => {
    if (isNewSession) {
      hasManualRecordStartRef.current = false;
      suppressTranscriptUpdatesRef.current = false;
    }
  }, [isNewSession]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- re-enables transcript updates once the voice recorder stops
  useEffect(() => {
    if (!isRecording) {
      suppressTranscriptUpdatesRef.current = false;
    }
  }, [isRecording]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the microphone cooldown timer when the button unmounts
  useEffect(() => {
    return () => {
      if (autoListenCooldownTimerRef.current) {
        clearTimeout(autoListenCooldownTimerRef.current);
        autoListenCooldownTimerRef.current = null;
      }
    };
  }, []);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- shows a toast for each voice recorder error
  useEffect(() => {
    if (error) {
      console.error("Voice recorder error:", error);
      toast.error(error);
    }
  }, [error]);

  const icon =
    isStarting || isProcessing
      ? IconLoader
      : isRecording
        ? SvgStopRecording
        : SvgMicrophone;

  // Disable when processing or TTS is playing (don't want to pick up TTS audio)
  const isDisabled =
    disabled ||
    isStarting ||
    isProcessing ||
    isTTSPlaying ||
    isTTSLoading ||
    isAwaitingAutoPlaybackStart;

  const label = isStarting
    ? t("microphoneButton.startingRecording.ariaLabel")
    : isRecording
      ? t("microphoneButton.stopRecording.ariaLabel")
      : t("microphoneButton.startRecording.ariaLabel");

  return (
    <Button
      disabled={isDisabled}
      icon={icon}
      onClick={handleClick}
      aria-busy={isStarting}
      aria-label={label}
      tooltip={label}
      prominence="tertiary"
    />
  );
}

export default MicrophoneButton;
