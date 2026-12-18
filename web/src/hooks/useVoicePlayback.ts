import { useState, useRef, useCallback, useEffect } from "react";
import { StreamingTTSPlayer } from "@/lib/streamingTTS";
import { useVoiceMode } from "@/providers/VoiceModeProvider";
import { stripMarkdownForTTS } from "@/lib/voice/utils";

export interface UseVoicePlaybackReturn {
  isPlaying: boolean;
  isLoading: boolean;
  error: string | null;
  play: (text: string, voice?: string, speed?: number) => Promise<void>;
  pause: () => void;
  stop: () => void;
}

export function useVoicePlayback(): UseVoicePlaybackReturn {
  const [isPlaying, setIsPlaying] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const playerRef = useRef<StreamingTTSPlayer | null>(null);
  const suppressPlayerErrorsRef = useRef(false);
  const {
    setManualTTSPlaying,
    isTTSMuted,
    registerManualTTSMuteHandler,
    registerManualTTSStopHandler,
    unregisterManualTTSStopHandler,
  } = useVoiceMode();
  // One identity for this player's stop, so the shared stop knows whose it
  // holds.
  const stopRef = useRef<() => void>(() => {});
  const [stopHandler] = useState(() => () => stopRef.current());

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- registers the player's mute handler with the voice mode provider until unmount
  useEffect(() => {
    registerManualTTSMuteHandler((muted) => {
      playerRef.current?.setMuted(muted);
    });
    return () => {
      registerManualTTSMuteHandler(null);
    };
  }, [registerManualTTSMuteHandler]);

  // The player owns its audio element. Without this, the audio of a button
  // that unmounts plays to its end with no control. Rely on stop() to report
  // onPlayingChange(false) when this player was playing, so unmounting an idle
  // button does not clear another button's playback state.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- stops the audio player and unregisters its stop handler on unmount
  useEffect(
    () => () => {
      suppressPlayerErrorsRef.current = true;
      playerRef.current?.stop();
      playerRef.current = null;
      unregisterManualTTSStopHandler(stopHandler);
    },
    [unregisterManualTTSStopHandler, stopHandler]
  );

  const stop = useCallback(() => {
    suppressPlayerErrorsRef.current = true;
    if (playerRef.current) {
      playerRef.current.stop();
      playerRef.current = null;
    }
    unregisterManualTTSStopHandler(stopHandler);
    setError(null);
    setIsPlaying(false);
    setIsLoading(false);
  }, [unregisterManualTTSStopHandler, stopHandler]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest stop for the handler registered with the voice mode provider
  useEffect(() => {
    stopRef.current = stop;
  }, [stop]);

  const pause = useCallback(() => {
    stop();
  }, [stop]);

  const play = useCallback(
    async (text: string, voice?: string, speed?: number) => {
      stop();
      suppressPlayerErrorsRef.current = false;
      setError(null);
      setIsLoading(true);

      // Strip markdown so TTS engines don't read syntax (e.g. "#") aloud literally.
      const cleanedText = stripMarkdownForTTS(text);

      let player: StreamingTTSPlayer | null = null;
      try {
        player = new StreamingTTSPlayer({
          onPlayingChange: (playing) => {
            if (playerRef.current !== player) return;
            setIsPlaying(playing);
            setManualTTSPlaying(playing);
            setIsLoading(false);
          },
          onError: (playbackError) => {
            if (
              playerRef.current !== player ||
              suppressPlayerErrorsRef.current
            ) {
              return;
            }
            console.error("Voice playback error:", playbackError);
            setManualTTSPlaying(false);
            setError(playbackError);
            setIsLoading(false);
            setIsPlaying(false);
          },
        });
        playerRef.current = player;
        player.setMuted(isTTSMuted);
        // The composer's read-aloud card stops this playback.
        registerManualTTSStopHandler(stopHandler);

        // A short download can finish before the buffered audio starts.
        // The player reports playback and empty responses via onPlayingChange.
        await player.speak(cleanedText, voice, speed);
      } catch (err) {
        if (playerRef.current !== player) return;
        if (err instanceof Error && err.name === "AbortError") {
          stop();
          return;
        }
        const message =
          err instanceof Error ? err.message : "Speech synthesis failed";
        setError(message);
        setIsLoading(false);
        setIsPlaying(false);
        setManualTTSPlaying(false);
      }
    },
    [
      isTTSMuted,
      setManualTTSPlaying,
      registerManualTTSStopHandler,
      stopHandler,
      stop,
    ]
  );

  return {
    isPlaying,
    isLoading,
    error,
    play,
    pause,
    stop,
  };
}
