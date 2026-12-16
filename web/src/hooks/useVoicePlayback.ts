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
    setManualTTSPlaying(false);
    unregisterManualTTSStopHandler(stopHandler);
    setError(null);
    setIsPlaying(false);
    setIsLoading(false);
  }, [setManualTTSPlaying, unregisterManualTTSStopHandler, stopHandler]);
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

      try {
        const player = new StreamingTTSPlayer({
          onPlayingChange: (playing) => {
            setIsPlaying(playing);
            setManualTTSPlaying(playing);
            if (playing) {
              setIsLoading(false);
            }
          },
          onError: (playbackError) => {
            if (suppressPlayerErrorsRef.current) {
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

        await player.speak(cleanedText, voice, speed);
        setIsLoading(false);
      } catch (err) {
        if (err instanceof Error && err.name === "AbortError") {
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
