"use client";

import React, {
  createContext,
  useContext,
  useState,
  useCallback,
  useRef,
  useEffect,
} from "react";
import { useUser } from "@/providers/UserProvider";
import { useVoiceStatus } from "@/hooks/useVoiceStatus";
import { INTERNAL_URL, IS_DEV } from "@/lib/constants";
import { stripMarkdownForTTS as cleanTextForTTS } from "@/lib/voice/utils";
import { fetchWebSocketToken } from "@/lib/websocketToken";
import { meterAudio, primeLevelMeter } from "@/lib/voice/levelMeter";

/** WebSocket path for TTS streaming (backend-direct, used in dev) */
const TTS_WS_PATH = "/voice/synthesize/stream";

/** WebSocket path for TTS streaming (proxied, used in production) */
const TTS_WS_PATH_PROXIED = "/api/voice/synthesize/stream";

/** API endpoint to fetch a short-lived WebSocket auth token */
/** Delay before starting audio playback to buffer initial chunks (ms) */
const AUDIO_START_DELAY_MS = 100;

/** Interval for checking if audio playback has ended (ms) */
const END_CHECK_INTERVAL_MS = 200;

/** Delay before retrying WebSocket end signal (ms) */
const WS_END_RETRY_DELAY_MS = 100;

/** Delay before checking finalizeStream readiness (ms) */
const FINALIZE_RETRY_DELAY_MS = 50;

/** Fast-start timer: how long to wait before sending first TTS chunk (ms) */
const FAST_START_DELAY_MS = 200;

/** Flush timer: how long to wait after punctuation before flushing (ms) */
const FLUSH_DELAY_MS = 250;

/** Safety timeout for TTS loading — resets state if generation stalls (ms) */
const TTS_LOADING_TIMEOUT_MS = 60_000;

/** Hard safety timeout for entire TTS playback session (ms).
 *  Prevents stuck audio from blocking the UI indefinitely. */
const TTS_SESSION_TIMEOUT_MS = 5 * 60 * 1000;

/** Characters revealed per second when audio duration is unknown */
const BASE_CHARS_PER_SECOND = 15;

/** How far ahead (in seconds) text reveal leads audio playback */
const REVEAL_LEAD_SECONDS = 0.28;

/** Max characters to reveal per animation frame (smooths catch-up) */
const MAX_CATCHUP_CHARS_PER_FRAME = 8;

interface VoiceModeContextType {
  /** Whether TTS audio is currently playing */
  isTTSPlaying: boolean;
  /** Whether manual read-aloud playback is currently speaking */
  isManualTTSPlaying: boolean;
  isManualTTSLoading: boolean;
  /** Whether TTS is loading/generating audio */
  isTTSLoading: boolean;
  /** Text that has been spoken so far (for synced display) */
  spokenText: string;
  /** Node id of the assistant message currently being spoken */
  activeMessageNodeId: number | null;
  /** Stream text for TTS - speaks sentences as they complete */
  streamTTS: (
    text: string,
    isComplete?: boolean,
    messageNodeId?: number
  ) => void;
  /** Stop TTS playback */
  stopTTS: (options?: { manual?: boolean }) => void;
  /** Increments when TTS is manually stopped by the user */
  manualStopCount: number;
  /** Reset state for new message */
  resetTTS: () => void;
  /** Audio playback progress (0-1) based on currentTime vs estimated duration */
  audioProgress: number;
  /** Number of clean characters to reveal based on audio progress */
  revealedCharCount: number;
  /** Whether audio sync is active for progressive text reveal */
  isAudioSyncActive: boolean;
  /** Whether auto-playback is enabled in user preferences */
  autoPlayback: boolean;
  /** True after text is queued for autoplay but before audio starts playing */
  isAwaitingAutoPlaybackStart: boolean;
  /** Whether TTS audio is muted */
  isTTSMuted: boolean;
  /** Toggle TTS mute state */
  toggleTTSMute: () => void;
  /** Set manual read-aloud speaking state for shared UI (e.g., waveform) */
  setManualTTSPlaying: (playing: boolean) => void;
  /** Register manual read-aloud mute handler so shared mute controls affect it */
  registerManualTTSMuteHandler: (
    handler: ((muted: boolean) => void) | null
  ) => void;
  /** Register the playing manual read-aloud's stop, so `stopReadAloud` can
   *  reach it. A new read-aloud first stops the one registered before it. */
  registerManualTTSStopHandler: (handler: () => void) => void;
  /** Unregister a read-aloud's stop when it stops; a newer read-aloud's
   *  stop stays. */
  unregisterManualTTSStopHandler: (handler: () => void) => void;
  /** Stops every read-aloud: voice mode's and a message's manual one. */
  stopReadAloud: () => void;
}

const VoiceModeContext = createContext<VoiceModeContextType | null>(null);

/**
 * Find the next natural chunk boundary in text.
 * Prefers sentence endings for natural speech rhythm.
 */
function findChunkBoundary(text: string): number {
  // Look for sentence endings (. ! ?) - these are natural speech breaks
  const sentenceRegex = /[.!?](?:\s|$)/g;
  let match;
  let lastSentenceEnd = -1;

  while ((match = sentenceRegex.exec(text)) !== null) {
    const endPos = match.index + 1;
    if (endPos >= 10) {
      lastSentenceEnd = endPos;
      if (endPos >= 30) return endPos;
    }
  }

  if (lastSentenceEnd > 0) return lastSentenceEnd;

  // Only break at clauses for very long text (150+ chars)
  if (text.length >= 150) {
    const clauseRegex = /[,;:]\s/g;
    while ((match = clauseRegex.exec(text)) !== null) {
      const endPos = match.index + 1;
      if (endPos >= 70) return endPos;
    }
  }

  // Break at word boundary for extremely long text (200+ chars)
  if (text.length >= 200) {
    const spaceIndex = text.lastIndexOf(" ", 120);
    if (spaceIndex > 80) return spaceIndex;
  }

  return -1;
}

export function VoiceModeProvider({ children }: { children: React.ReactNode }) {
  const { user } = useUser();
  const { ttsEnabled } = useVoiceStatus();
  const autoPlayback =
    (user?.preferences?.voice_auto_playback ?? false) && ttsEnabled;
  const playbackSpeed = user?.preferences?.voice_playback_speed ?? 1.0;

  const [isTTSPlaying, setIsTTSPlaying] = useState(false);
  const [manualTTS, setManualTTS] = useState<"idle" | "loading" | "playing">(
    "idle"
  );
  const setManualTTSPlaying = useCallback((playing: boolean) => {
    setManualTTS(playing ? "playing" : "idle");
  }, []);
  const [isTTSLoading, setIsTTSLoading] = useState(false);
  const [spokenText, setSpokenText] = useState("");
  const [activeMessageNodeId, setActiveMessageNodeId] = useState<number | null>(
    null
  );
  const [isAwaitingAutoPlaybackStart, setIsAwaitingAutoPlaybackStart] =
    useState(false);
  const [manualStopCount, setManualStopCount] = useState(0);
  const [isTTSMuted, setIsTTSMuted] = useState(false);
  const [pendingWsConnection, setPendingWsConnection] = useState<{
    id: number;
    url: string;
    speed: number;
  } | null>(null);
  const manualTTSMuteHandlerRef = useRef<((muted: boolean) => void) | null>(
    null
  );
  const manualTTSStopHandlerRef = useRef<(() => void) | null>(null);

  const [audioProgress, setAudioProgress] = useState(0);
  const [totalSpokenCharCount, setTotalSpokenCharCount] = useState(0);
  const [revealedCharCount, setRevealedCharCount] = useState(0);

  const wsRef = useRef<WebSocket | null>(null);
  const mediaSourceRef = useRef<MediaSource | null>(null);
  const sourceBufferRef = useRef<SourceBuffer | null>(null);
  const audioElementRef = useRef<HTMLAudioElement | null>(null);
  // Releases the live waveform's tap on the audio element.
  const releaseMeterRef = useRef<() => void>(() => {});

  // The live waveform's audio context starts on the first click or key.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- adds the window listeners that start the Web Audio level meter
  useEffect(() => {
    primeLevelMeter();
  }, []);
  const audioUrlRef = useRef<string | null>(null);
  const pendingChunksRef = useRef<Uint8Array[]>([]);
  const isAppendingRef = useRef(false);
  const isPlayingRef = useRef(false);
  const hasStartedPlaybackRef = useRef(false);

  const totalBytesReceivedRef = useRef(0);
  const animationFrameRef = useRef<number | null>(null);
  const lastRevealedCharCountRef = useRef(0);

  const committedPositionRef = useRef(0);
  const lastRawTextRef = useRef("");
  const pendingTextRef = useRef<string[]>([]);
  const isConnectingRef = useRef(false);
  const connectAttemptRef = useRef(0);
  const connectingWsRef = useRef<WebSocket | null>(null);

  const flushTimerRef = useRef<NodeJS.Timeout | null>(null);
  const fastStartTimerRef = useRef<NodeJS.Timeout | null>(null);
  const loadingTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const endCheckIntervalRef = useRef<NodeJS.Timeout | null>(null);
  const sessionTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const hasSpokenFirstChunkRef = useRef(false);
  const hasSignaledEndRef = useRef(false);
  const streamEndedRef = useRef(false);

  const processNextChunk = useCallback(function processNextChunk() {
    if (
      isAppendingRef.current ||
      pendingChunksRef.current.length === 0 ||
      !sourceBufferRef.current ||
      sourceBufferRef.current.updating
    ) {
      return;
    }

    const chunk = pendingChunksRef.current.shift();
    if (chunk) {
      isAppendingRef.current = true;
      try {
        const buffer = chunk.buffer.slice(
          chunk.byteOffset,
          chunk.byteOffset + chunk.byteLength
        ) as ArrayBuffer;
        sourceBufferRef.current.appendBuffer(buffer);
      } catch {
        isAppendingRef.current = false;
        processNextChunk();
      }
    }
  }, []);

  const finalizeStream = useCallback(function finalizeStream() {
    if (pendingChunksRef.current.length > 0 || isAppendingRef.current) {
      setTimeout(() => finalizeStream(), FINALIZE_RETRY_DELAY_MS);
      return;
    }

    streamEndedRef.current = true;

    // Don't call endOfStream if no audio was received - it causes errors
    if (totalBytesReceivedRef.current === 0) {
      return;
    }

    if (
      mediaSourceRef.current &&
      mediaSourceRef.current.readyState === "open" &&
      sourceBufferRef.current &&
      !sourceBufferRef.current.updating
    ) {
      try {
        mediaSourceRef.current.endOfStream();
      } catch {}
    }

    if (endCheckIntervalRef.current) {
      clearInterval(endCheckIntervalRef.current);
      endCheckIntervalRef.current = null;
    }

    endCheckIntervalRef.current = setInterval(() => {
      const audioEl = audioElementRef.current;

      if (!audioEl || !streamEndedRef.current) {
        if (endCheckIntervalRef.current) {
          clearInterval(endCheckIntervalRef.current);
          endCheckIntervalRef.current = null;
        }
        return;
      }

      // Only check audio.ended - don't use duration comparison as it's unreliable
      // with MediaSource streaming (duration updates as chunks arrive)
      const hasEnded = audioEl.ended;

      if (hasEnded && isPlayingRef.current) {
        isPlayingRef.current = false;
        setIsTTSPlaying(false);
        setActiveMessageNodeId(null);
        setIsAwaitingAutoPlaybackStart(false);
        if (endCheckIntervalRef.current) {
          clearInterval(endCheckIntervalRef.current);
          endCheckIntervalRef.current = null;
        }
      }
    }, END_CHECK_INTERVAL_MS);
    // No fixed timeout fallback here.
    // Long responses can legitimately continue playing well past 10s after stream end.
    // We rely on onended / interval end detection instead.
  }, []);

  const initMediaSource = useCallback(async () => {
    if (!window.MediaSource || !MediaSource.isTypeSupported("audio/mpeg")) {
      return false;
    }

    // Clean up any existing MediaSource before creating a new one
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }
    releaseMeterRef.current();
    releaseMeterRef.current = () => {};
    if (audioElementRef.current) {
      audioElementRef.current.pause();
      audioElementRef.current.src = "";
      audioElementRef.current = null;
    }
    if (
      mediaSourceRef.current &&
      mediaSourceRef.current.readyState === "open"
    ) {
      try {
        if (sourceBufferRef.current) {
          mediaSourceRef.current.removeSourceBuffer(sourceBufferRef.current);
        }
        mediaSourceRef.current.endOfStream();
      } catch {}
    }
    mediaSourceRef.current = null;
    sourceBufferRef.current = null;

    mediaSourceRef.current = new MediaSource();
    audioElementRef.current = new Audio();
    audioUrlRef.current = URL.createObjectURL(mediaSourceRef.current);
    audioElementRef.current.src = audioUrlRef.current;
    releaseMeterRef.current = meterAudio(audioElementRef.current);

    audioElementRef.current.onplay = () => {
      if (!isPlayingRef.current) {
        isPlayingRef.current = true;
        setIsTTSPlaying(true);
        setIsAwaitingAutoPlaybackStart(false);
      }
    };

    audioElementRef.current.onended = () => {
      isPlayingRef.current = false;
      setIsTTSPlaying(false);
      setActiveMessageNodeId(null);
      setIsAwaitingAutoPlaybackStart(false);
    };

    audioElementRef.current.onerror = () => {
      const audioEl = audioElementRef.current;
      const mediaError = audioEl?.error;

      if (!mediaError || mediaError.code === undefined) {
        return;
      }

      isPlayingRef.current = false;
      setIsTTSPlaying(false);
      setActiveMessageNodeId(null);
      setIsAwaitingAutoPlaybackStart(false);
    };

    await new Promise<void>((resolve, reject) => {
      const mediaSource = mediaSourceRef.current;
      if (!mediaSource) {
        reject(new Error("MediaSource not initialized"));
        return;
      }

      mediaSource.onsourceopen = () => {
        try {
          sourceBufferRef.current = mediaSource.addSourceBuffer("audio/mpeg");
          sourceBufferRef.current.mode = "sequence";

          sourceBufferRef.current.onupdateend = () => {
            isAppendingRef.current = false;
            processNextChunk();
          };

          resolve();
        } catch (err) {
          reject(err);
        }
      };

      mediaSource.onsourceclose = () => {
        if (mediaSourceRef.current?.readyState === "closed") {
          reject(new Error("MediaSource closed unexpectedly"));
        }
      };
    });

    return true;
  }, [processNextChunk]);

  const handleAudioData = useCallback(
    async (data: ArrayBuffer) => {
      totalBytesReceivedRef.current += data.byteLength;

      setIsAwaitingAutoPlaybackStart(false);

      pendingChunksRef.current.push(new Uint8Array(data));
      processNextChunk();

      // Start playback after first chunk
      if (!hasStartedPlaybackRef.current && audioElementRef.current) {
        // Small delay to buffer a bit before starting
        setTimeout(() => {
          const audioEl = audioElementRef.current;
          if (!audioEl || hasStartedPlaybackRef.current) {
            return;
          }

          audioEl
            .play()
            .then(() => {
              hasStartedPlaybackRef.current = true;
            })
            .catch(() => {});
        }, AUDIO_START_DELAY_MS);
      }
    },
    [processNextChunk]
  );

  const getWebSocketUrl = useCallback(async () => {
    const token = await fetchWebSocketToken();

    // In development, the Next.js dev server (port 3000) does not proxy
    // WebSocket connections, so we connect directly to the backend (port 8080).
    // In production, the reverse proxy handles the /api prefix routing.
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = IS_DEV ? new URL(INTERNAL_URL).host : window.location.host;
    const path = IS_DEV ? TTS_WS_PATH : TTS_WS_PATH_PROXIED;
    return `${protocol}//${host}${path}?token=${encodeURIComponent(token)}`;
  }, []);

  const connectWebSocket = useCallback(async () => {
    if (
      wsRef.current?.readyState === WebSocket.OPEN ||
      wsRef.current?.readyState === WebSocket.CONNECTING ||
      isConnectingRef.current
    ) {
      return;
    }

    isConnectingRef.current = true;
    const attemptId = connectAttemptRef.current + 1;
    connectAttemptRef.current = attemptId;

    try {
      const initialized = await initMediaSource();
      if (!initialized || connectAttemptRef.current !== attemptId) {
        if (connectAttemptRef.current === attemptId) {
          isConnectingRef.current = false;
        }
        return;
      }

      const wsUrl = await getWebSocketUrl();
      // Stale attempt: a newer connect/disconnect owns the flags now.
      if (connectAttemptRef.current !== attemptId) {
        return;
      }

      setPendingWsConnection({
        id: attemptId,
        url: wsUrl,
        speed: playbackSpeed,
      });
    } catch {
      if (connectAttemptRef.current === attemptId) {
        isConnectingRef.current = false;
      }
    }
  }, [getWebSocketUrl, initMediaSource, playbackSpeed]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- opens the TTS WebSocket for a pending connection and handles its events
  useEffect(() => {
    if (!pendingWsConnection) {
      return;
    }
    const ws = new WebSocket(pendingWsConnection.url);
    connectingWsRef.current = ws;

    ws.onopen = () => {
      // Stale socket (a newer attempt superseded this one): drop it silently.
      if (connectAttemptRef.current !== pendingWsConnection.id) {
        ws.close();
        return;
      }
      if (connectingWsRef.current === ws) {
        connectingWsRef.current = null;
      }
      isConnectingRef.current = false;
      ws.send(
        JSON.stringify({
          type: "config",
          speed: pendingWsConnection.speed,
        })
      );

      for (const text of pendingTextRef.current) {
        ws.send(JSON.stringify({ type: "synthesize", text }));
      }
      pendingTextRef.current = [];
    };

    ws.onmessage = async (event) => {
      if (connectAttemptRef.current !== pendingWsConnection.id) {
        return;
      }
      if (event.data instanceof Blob) {
        const arrayBuffer = await event.data.arrayBuffer();
        // Re-check after the await: a supersede during decoding must not
        // append this socket's audio to the replacement stream.
        if (connectAttemptRef.current !== pendingWsConnection.id) {
          return;
        }
        handleAudioData(arrayBuffer);
      } else if (typeof event.data === "string") {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "audio_done") {
            if (loadingTimeoutRef.current) {
              clearTimeout(loadingTimeoutRef.current);
              loadingTimeoutRef.current = null;
            }
            setIsTTSLoading(false);
            finalizeStream();
          }
        } catch {}
      }
    };

    ws.onerror = () => {
      if (connectAttemptRef.current !== pendingWsConnection.id) {
        return;
      }
      isConnectingRef.current = false;
      setIsTTSLoading(false);
      setIsAwaitingAutoPlaybackStart(false);
    };

    ws.onclose = () => {
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      if (connectingWsRef.current === ws) {
        connectingWsRef.current = null;
      }
      // Stale socket closing must not reset the active attempt's stream state.
      if (connectAttemptRef.current !== pendingWsConnection.id) {
        return;
      }
      isConnectingRef.current = false;
      setIsTTSLoading(false);
      setIsAwaitingAutoPlaybackStart(false);
      finalizeStream();
    };

    wsRef.current = ws;

    return () => {
      try {
        ws.close();
      } catch {}
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      if (connectingWsRef.current === ws) {
        connectingWsRef.current = null;
      }
      // Only the still-current attempt may release the connecting flag. A
      // superseding attempt already owns it.
      if (connectAttemptRef.current === pendingWsConnection.id) {
        isConnectingRef.current = false;
      }
    };
  }, [pendingWsConnection, handleAudioData, finalizeStream]);

  const stopTTS = useCallback((options?: { manual?: boolean }) => {
    if (flushTimerRef.current) {
      clearTimeout(flushTimerRef.current);
      flushTimerRef.current = null;
    }
    if (fastStartTimerRef.current) {
      clearTimeout(fastStartTimerRef.current);
      fastStartTimerRef.current = null;
    }
    if (loadingTimeoutRef.current) {
      clearTimeout(loadingTimeoutRef.current);
      loadingTimeoutRef.current = null;
    }
    if (endCheckIntervalRef.current) {
      clearInterval(endCheckIntervalRef.current);
      endCheckIntervalRef.current = null;
    }
    if (sessionTimeoutRef.current) {
      clearTimeout(sessionTimeoutRef.current);
      sessionTimeoutRef.current = null;
    }

    // Revoke blob URL to prevent memory leak
    if (audioUrlRef.current) {
      URL.revokeObjectURL(audioUrlRef.current);
      audioUrlRef.current = null;
    }

    releaseMeterRef.current();
    releaseMeterRef.current = () => {};
    if (audioElementRef.current) {
      audioElementRef.current.pause();
      audioElementRef.current.src = "";
      audioElementRef.current = null;
    }

    if (
      mediaSourceRef.current &&
      mediaSourceRef.current.readyState === "open"
    ) {
      try {
        if (sourceBufferRef.current) {
          mediaSourceRef.current.removeSourceBuffer(sourceBufferRef.current);
        }
        mediaSourceRef.current.endOfStream();
      } catch {}
    }

    mediaSourceRef.current = null;
    sourceBufferRef.current = null;
    pendingChunksRef.current = [];
    isAppendingRef.current = false;
    hasStartedPlaybackRef.current = false;
    pendingTextRef.current = [];
    isPlayingRef.current = false;
    hasSignaledEndRef.current = false;
    isConnectingRef.current = false;
    streamEndedRef.current = false;

    const ws = wsRef.current ?? connectingWsRef.current;
    if (ws) {
      try {
        ws.send(JSON.stringify({ type: "end" }));
        ws.close();
      } catch {}
    }
    wsRef.current = null;
    connectingWsRef.current = null;
    connectAttemptRef.current += 1;
    setPendingWsConnection(null);

    setIsTTSPlaying(false);
    setIsTTSLoading(false);
    setIsAwaitingAutoPlaybackStart(false);
    if (options?.manual) {
      setManualStopCount((count) => count + 1);
    }
  }, []);

  const sendTextToTTS = useCallback(
    (text: string) => {
      if (!text.trim()) return;

      setIsTTSLoading(true);
      setIsAwaitingAutoPlaybackStart(true);
      setSpokenText((prev) => (prev ? prev + " " + text : text));

      setTotalSpokenCharCount((prev) => prev + text.length);

      // Set a timeout to reset loading state if TTS doesn't complete
      if (loadingTimeoutRef.current) {
        clearTimeout(loadingTimeoutRef.current);
      }
      loadingTimeoutRef.current = setTimeout(() => {
        setIsTTSLoading(false);
        setIsTTSPlaying(false);
      }, TTS_LOADING_TIMEOUT_MS);

      // Hard safety timeout: if the entire TTS session hasn't finished in 5 minutes,
      // force cleanup to prevent the UI from being stuck indefinitely.
      if (!sessionTimeoutRef.current) {
        sessionTimeoutRef.current = setTimeout(() => {
          sessionTimeoutRef.current = null;
          stopTTS();
        }, TTS_SESSION_TIMEOUT_MS);
      }

      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "synthesize", text }));
      } else {
        pendingTextRef.current.push(text);
        connectWebSocket();
      }
    },
    [connectWebSocket, stopTTS]
  );

  const streamTTS = useCallback(
    (text: string, isComplete: boolean = false, messageNodeId?: number) => {
      if (!autoPlayback) {
        return;
      }

      if (typeof messageNodeId === "number") {
        setActiveMessageNodeId((prev) =>
          prev === messageNodeId ? prev : messageNodeId
        );
      }

      if (text === lastRawTextRef.current && !isComplete) return;
      lastRawTextRef.current = text;

      if (flushTimerRef.current) {
        clearTimeout(flushTimerRef.current);
        flushTimerRef.current = null;
      }
      if (fastStartTimerRef.current) {
        clearTimeout(fastStartTimerRef.current);
        fastStartTimerRef.current = null;
      }

      const cleanedText = cleanTextForTTS(text);
      const uncommittedText = cleanedText.slice(committedPositionRef.current);

      // On completion, we must still signal "end" even if there's no new text.
      // Otherwise ElevenLabs waits for more input and eventually times out.
      if (uncommittedText.length === 0) {
        if (isComplete && !hasSignaledEndRef.current) {
          hasSignaledEndRef.current = true;

          if (wsRef.current?.readyState === WebSocket.OPEN) {
            wsRef.current.send(JSON.stringify({ type: "end" }));
          } else {
            const sendEnd = () => {
              if (wsRef.current?.readyState === WebSocket.OPEN) {
                if (pendingTextRef.current.length === 0) {
                  wsRef.current.send(JSON.stringify({ type: "end" }));
                } else {
                  setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
                }
              } else if (wsRef.current?.readyState === WebSocket.CONNECTING) {
                setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
              }
            };
            setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
          }
        }
        return;
      }

      let remaining = uncommittedText;
      let offset = 0;

      while (remaining.length > 0) {
        const boundaryIndex = findChunkBoundary(remaining);

        if (boundaryIndex > 0) {
          const chunkText = remaining.slice(0, boundaryIndex).trim();
          if (chunkText.length > 0) {
            sendTextToTTS(chunkText);
            hasSpokenFirstChunkRef.current = true;
          }
          offset += boundaryIndex;
          remaining = remaining.slice(boundaryIndex).trim();
        } else {
          break;
        }
      }

      committedPositionRef.current += offset;

      if (isComplete && remaining.trim().length > 0) {
        sendTextToTTS(remaining.trim());
        committedPositionRef.current = cleanedText.length;
        hasSpokenFirstChunkRef.current = true;
      }

      // When streaming is complete, signal end to flush remaining audio
      if (isComplete && !hasSignaledEndRef.current) {
        hasSignaledEndRef.current = true;

        if (wsRef.current?.readyState === WebSocket.OPEN) {
          wsRef.current.send(JSON.stringify({ type: "end" }));
        } else {
          const sendEnd = () => {
            if (wsRef.current?.readyState === WebSocket.OPEN) {
              if (pendingTextRef.current.length === 0) {
                wsRef.current.send(JSON.stringify({ type: "end" }));
              } else {
                setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
              }
            } else if (wsRef.current?.readyState === WebSocket.CONNECTING) {
              setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
            }
          };
          setTimeout(sendEnd, WS_END_RETRY_DELAY_MS);
        }
      }

      const currentUncommitted = cleanedText
        .slice(committedPositionRef.current)
        .trim();

      // Fast start: send the first TTS chunk as soon as we have enough text (20+ chars)
      // without waiting for a full sentence boundary. This reduces perceived latency —
      // the user hears audio begin within ~200ms of the first text arriving, rather than
      // waiting for the LLM to produce a complete sentence.
      if (
        !hasSpokenFirstChunkRef.current &&
        currentUncommitted.length >= 20 &&
        !isComplete
      ) {
        fastStartTimerRef.current = setTimeout(() => {
          if (hasSpokenFirstChunkRef.current) return;

          const nowCleaned = cleanTextForTTS(lastRawTextRef.current);
          const nowUncommitted = nowCleaned
            .slice(committedPositionRef.current)
            .trim();

          if (nowUncommitted.length >= 20) {
            // Find a reasonable break point
            let breakPoint = nowUncommitted.length;
            const spaceIdx = nowUncommitted.lastIndexOf(" ", 50);
            if (spaceIdx >= 15) breakPoint = spaceIdx;

            const chunk = nowUncommitted.slice(0, breakPoint).trim();
            if (chunk.length > 0) {
              sendTextToTTS(chunk);
              committedPositionRef.current += breakPoint;
              hasSpokenFirstChunkRef.current = true;
            }
          }
        }, FAST_START_DELAY_MS);
      }

      if (
        currentUncommitted.length > 0 &&
        !isComplete &&
        /[.!?]$/.test(currentUncommitted)
      ) {
        flushTimerRef.current = setTimeout(() => {
          const nowCleaned = cleanTextForTTS(lastRawTextRef.current);
          const nowUncommitted = nowCleaned
            .slice(committedPositionRef.current)
            .trim();

          if (nowUncommitted.length > 0) {
            sendTextToTTS(nowUncommitted);
            committedPositionRef.current = nowCleaned.length;
            hasSpokenFirstChunkRef.current = true;
          }
        }, FLUSH_DELAY_MS);
      }
    },
    [autoPlayback, sendTextToTTS]
  );

  const resetTTS = useCallback(() => {
    stopTTS();
    if (sessionTimeoutRef.current) {
      clearTimeout(sessionTimeoutRef.current);
      sessionTimeoutRef.current = null;
    }
    committedPositionRef.current = 0;
    lastRawTextRef.current = "";
    hasSpokenFirstChunkRef.current = false;
    hasSignaledEndRef.current = false;
    setSpokenText("");
    setActiveMessageNodeId(null);
    setIsAwaitingAutoPlaybackStart(false);
    setIsTTSMuted(false);
    setManualTTS("idle");

    totalBytesReceivedRef.current = 0;
    setAudioProgress(0);
    setTotalSpokenCharCount(0);
    setRevealedCharCount(0);
    lastRevealedCharCountRef.current = 0;

    if (animationFrameRef.current) {
      cancelAnimationFrame(animationFrameRef.current);
      animationFrameRef.current = null;
    }
  }, [stopTTS]);

  const toggleTTSMute = useCallback(() => {
    setIsTTSMuted((prev) => !prev);
  }, []);

  // Audio element and manual handler track the committed mute state, so every
  // path that changes it (toggle, reset) stays in sync.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- applies the mute state to the audio element and the manual mute handler
  useEffect(() => {
    if (audioElementRef.current) {
      audioElementRef.current.muted = isTTSMuted;
    }
    manualTTSMuteHandlerRef.current?.(isTTSMuted);
  }, [isTTSMuted]);

  const registerManualTTSMuteHandler = useCallback(
    (handler: ((muted: boolean) => void) | null) => {
      manualTTSMuteHandlerRef.current = handler;
      if (handler) {
        handler(isTTSMuted);
      }
    },
    [isTTSMuted]
  );

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- animation frame loop that tracks audio playback to reveal text
  useEffect(() => {
    if (!isTTSPlaying || !audioElementRef.current) {
      return;
    }

    const updateProgress = () => {
      const audio = audioElementRef.current;
      if (!audio) return;

      const effectiveSeconds = Math.max(
        audio.currentTime + REVEAL_LEAD_SECONDS,
        0
      );
      const hasDuration = Number.isFinite(audio.duration) && audio.duration > 0;
      const rawTargetChars = hasDuration
        ? Math.floor(
            Math.min(effectiveSeconds / audio.duration, 1) *
              totalSpokenCharCount
          )
        : Math.floor(effectiveSeconds * BASE_CHARS_PER_SECOND * playbackSpeed);
      const targetChars = Math.max(
        0,
        Math.min(rawTargetChars, totalSpokenCharCount)
      );

      // Smooth catch-up to avoid sudden end-of-response jumps.
      const prevChars = lastRevealedCharCountRef.current;
      const nextChars =
        targetChars > prevChars + MAX_CATCHUP_CHARS_PER_FRAME
          ? prevChars + MAX_CATCHUP_CHARS_PER_FRAME
          : targetChars;
      lastRevealedCharCountRef.current = nextChars;
      setRevealedCharCount(nextChars);

      let progress = 0;
      if (totalSpokenCharCount > 0) {
        progress = Math.min(nextChars / totalSpokenCharCount, 1);
      }

      setAudioProgress(progress);

      if (isTTSPlaying) {
        animationFrameRef.current = requestAnimationFrame(updateProgress);
      }
    };

    animationFrameRef.current = requestAnimationFrame(updateProgress);

    return () => {
      if (animationFrameRef.current) {
        cancelAnimationFrame(animationFrameRef.current);
        animationFrameRef.current = null;
      }
    };
  }, [isTTSPlaying, totalSpokenCharCount]);

  // Reset TTS state when voice auto-playback is disabled
  // This prevents the mic button from being stuck disabled
  const prevAutoPlaybackRef = useRef(autoPlayback);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- stops the TTS audio and its socket when auto-playback turns off
  useEffect(() => {
    if (prevAutoPlaybackRef.current && !autoPlayback) {
      resetTTS();
    }
    prevAutoPlaybackRef.current = autoPlayback;
  }, [autoPlayback, resetTTS]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- closes the timers, the WebSocket and the audio element on unmount
  useEffect(() => {
    return () => {
      if (flushTimerRef.current) clearTimeout(flushTimerRef.current);
      if (fastStartTimerRef.current) clearTimeout(fastStartTimerRef.current);
      if (loadingTimeoutRef.current) clearTimeout(loadingTimeoutRef.current);
      if (endCheckIntervalRef.current)
        clearInterval(endCheckIntervalRef.current);
      if (animationFrameRef.current)
        cancelAnimationFrame(animationFrameRef.current);
      if (sessionTimeoutRef.current) clearTimeout(sessionTimeoutRef.current);
      if (audioUrlRef.current) {
        URL.revokeObjectURL(audioUrlRef.current);
      }
      const ws = wsRef.current ?? connectingWsRef.current;
      if (ws) {
        try {
          ws.close();
        } catch (err) {
          // WebSocket may already be closed or in CLOSING state — non-critical
          console.warn("Failed to close TTS WebSocket during cleanup:", err);
        }
      }
      wsRef.current = null;
      connectingWsRef.current = null;
      releaseMeterRef.current();
      if (audioElementRef.current) {
        try {
          audioElementRef.current.pause();
          audioElementRef.current.src = "";
        } catch {}
      }
      if (
        mediaSourceRef.current &&
        mediaSourceRef.current.readyState === "open"
      ) {
        try {
          mediaSourceRef.current.endOfStream();
        } catch {}
      }
    };
  }, []);

  const isAudioSyncActive = autoPlayback && (isTTSPlaying || isTTSLoading);

  const registerManualTTSStopHandler = useCallback((handler: () => void) => {
    const previous = manualTTSStopHandlerRef.current;
    manualTTSStopHandlerRef.current = handler;
    // Each message's button has its own player: one read-aloud at a time.
    if (previous && previous !== handler) previous();
    setManualTTS("loading");
  }, []);
  const unregisterManualTTSStopHandler = useCallback((handler: () => void) => {
    if (manualTTSStopHandlerRef.current === handler) {
      manualTTSStopHandlerRef.current = null;
      setManualTTS("idle");
    }
  }, []);
  const stopReadAloud = useCallback(() => {
    stopTTS({ manual: true });
    manualTTSStopHandlerRef.current?.();
  }, [stopTTS]);

  return (
    <VoiceModeContext.Provider
      value={{
        isTTSPlaying,
        isManualTTSPlaying: manualTTS === "playing",
        isManualTTSLoading: manualTTS === "loading",
        isTTSLoading,
        spokenText,
        activeMessageNodeId,
        streamTTS,
        stopTTS,
        manualStopCount,
        resetTTS,
        audioProgress,
        revealedCharCount,
        isAudioSyncActive,
        autoPlayback,
        isAwaitingAutoPlaybackStart,
        isTTSMuted,
        toggleTTSMute,
        setManualTTSPlaying,
        registerManualTTSMuteHandler,
        registerManualTTSStopHandler,
        unregisterManualTTSStopHandler,
        stopReadAloud,
      }}
    >
      {children}
    </VoiceModeContext.Provider>
  );
}

export function useVoiceMode(): VoiceModeContextType {
  const context = useContext(VoiceModeContext);
  if (!context) {
    throw new Error("useVoiceMode must be used within VoiceModeProvider");
  }
  return context;
}
