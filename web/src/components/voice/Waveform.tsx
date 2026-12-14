"use client";

import { useEffect, useState, useMemo, useRef } from "react";
import { useTranslations } from "next-intl";
import { cn } from "@opal/utils";
import { formatElapsedTime } from "@/lib/dateUtils";
import { readLevel } from "@/lib/voice/levelMeter";
import { Button, Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  SvgMicrophone,
  SvgMicrophoneOff,
  SvgStop,
  SvgVolume,
  SvgVolumeOff,
} from "@opal/icons";

const RECORDING_BAR_COUNT = 120;
const MIN_BAR_HEIGHT = 2;
const MAX_BAR_HEIGHT = 16;

// A speaking bar and its gap: 3px + 2px. The row holds as many as fit.
const SPEAKING_BAR_PITCH = 5;
const SPEAKING_BAR_GAP = 2;
// A live speaking bar is never shorter than it is wide, so it stays a pill.
const SPEAKING_MIN_BAR_HEIGHT = 3;

interface WaveformProps {
  /** Visual style and behavior variant */
  variant: "speaking" | "recording";
  /** Whether the waveform is actively animating */
  isActive: boolean;
  /** Whether audio is muted */
  isMuted?: boolean;
  /** Current microphone audio level (0-1), only used for recording variant */
  audioLevel?: number;
  /** Callback when mute button is clicked */
  onMuteToggle?: () => void;
  /** Stops the playback: a red stop button at the end, for the speaking
   *  variant. */
  onStop?: () => void;
}

function Waveform({
  variant,
  isActive,
  isMuted = false,
  audioLevel = 0,
  onMuteToggle,
  onStop,
}: WaveformProps) {
  const t = useTranslations("chat.messages");
  const stopLabel = t("tts.stopButton.tooltip");
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [barHeights, setBarHeights] = useState<number[]>(() =>
    Array.from({ length: RECORDING_BAR_COUNT }, () => MIN_BAR_HEIGHT)
  );
  const animationRef = useRef<number | null>(null);
  const lastPushTimeRef = useRef(0);
  const audioLevelRef = useRef(audioLevel);

  useEffect(() => {
    audioLevelRef.current = audioLevel;
  }, [audioLevel]);

  // The speaking bars fill the row's width, whole bars only.
  const [speakingBarCount, setSpeakingBarCount] = useState(0);
  const speakingRowRef = useRef<HTMLDivElement>(null);
  const speaking = variant === "speaking";
  useEffect(() => {
    const element = speakingRowRef.current;
    if (!speaking || !isActive || element === null) return;
    const observer = new ResizeObserver(([entry]) => {
      const width = entry?.contentRect.width ?? 0;
      setSpeakingBarCount(
        Math.max(0, Math.floor((width + SPEAKING_BAR_GAP) / SPEAKING_BAR_PITCH))
      );
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [speaking, isActive]);
  const speakingBars = useMemo(() => {
    return Array.from({ length: speakingBarCount }, (_, i) => ({
      id: i,
      baseHeight: Math.sin(i * 0.4) * 5 + 8,
      delay: i * 0.025,
    }));
  }, [speakingBarCount]);

  // Live: the bars scroll the read-aloud audio's loudness, as the recording
  // bars scroll the microphone's. Without a tap on the audio, they animate.
  const speakingBarRefs = useRef<(HTMLDivElement | null)[]>([]);
  const speakingLevelsRef = useRef<number[]>([]);
  const isMutedRef = useRef(isMuted);
  useEffect(() => {
    isMutedRef.current = isMuted;
  }, [isMuted]);
  const [isSpeakingLive, setIsSpeakingLive] = useState(false);
  useEffect(() => {
    if (!speaking || !isActive) return;
    let frame = 0;
    let lastPush = 0;
    let live = false;
    const tick = (timestamp: number) => {
      frame = requestAnimationFrame(tick);
      if (timestamp - lastPush < 50) return;
      lastPush = timestamp;
      const level = readLevel();
      // A stop releases the tap before the card's exit ends: the bars then
      // keep their last heights, never the animation again.
      if (level === null) return;
      if (!live) {
        live = true;
        setIsSpeakingLive(true);
      }
      const levels = speakingLevelsRef.current;
      levels.push(isMutedRef.current ? 0 : level);
      // Unmounted bars leave null slots behind; only mounted ones count.
      const bars = speakingBarRefs.current.filter(
        (bar): bar is HTMLDivElement => bar !== null
      );
      if (levels.length > bars.length)
        levels.splice(0, levels.length - bars.length);
      // The newest level is the last bar; older ones scroll left.
      const offset = bars.length - levels.length;
      bars.forEach((bar, index) => {
        const value = levels[index - offset] ?? 0;
        bar.style.height = `${
          SPEAKING_MIN_BAR_HEIGHT +
          value * (MAX_BAR_HEIGHT - SPEAKING_MIN_BAR_HEIGHT)
        }px`;
      });
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [speaking, isActive]);

  useEffect(() => {
    if (variant !== "recording") return;

    if (!isActive) {
      setElapsedSeconds(0);
      return;
    }

    const interval = setInterval(() => {
      setElapsedSeconds((prev) => prev + 1);
    }, 1000);

    return () => clearInterval(interval);
  }, [variant, isActive]);

  useEffect(() => {
    if (variant !== "recording") return;

    if (!isActive) {
      setBarHeights(
        Array.from({ length: RECORDING_BAR_COUNT }, () => MIN_BAR_HEIGHT)
      );
      lastPushTimeRef.current = 0;
      return;
    }

    const updateBars = (timestamp: number) => {
      if (timestamp - lastPushTimeRef.current >= 50) {
        lastPushTimeRef.current = timestamp;
        const level = isMuted ? 0 : audioLevelRef.current;
        const height =
          MIN_BAR_HEIGHT + level * (MAX_BAR_HEIGHT - MIN_BAR_HEIGHT);

        setBarHeights((prev) => {
          const next = prev.slice(1);
          next.push(height);
          return next;
        });
      }

      animationRef.current = requestAnimationFrame(updateBars);
    };

    animationRef.current = requestAnimationFrame(updateBars);

    return () => {
      if (animationRef.current) {
        cancelAnimationFrame(animationRef.current);
        animationRef.current = null;
      }
    };
  }, [variant, isActive, isMuted]);

  const formattedTime = useMemo(
    () => formatElapsedTime(elapsedSeconds),
    [elapsedSeconds]
  );

  if (!isActive) {
    return null;
  }

  // Both variants share one card: the bars, then the trailing controls.
  return (
    <Card padding={1} rounding={3} shadow="sm">
      <Section
        flexDirection="row"
        alignItems="center"
        gap={2}
        height="fit"
        padding={[0, 0, 0, 1.5]}
      >
        {speaking ? (
          // Fills the row with whole bars, so none is cut at the ends.
          <div
            ref={speakingRowRef}
            className="flex-1 min-w-0 flex items-center gap-[2px] h-4"
          >
            {speakingBars.map((bar, index) =>
              isSpeakingLive ? (
                <div
                  key={bar.id}
                  ref={(element) => {
                    speakingBarRefs.current[index] = element;
                  }}
                  // The live loop sets the height.
                  className="w-[3px] shrink-0 rounded-full bg-theme-blue-05 transition-[height] duration-75"
                  style={{ height: `${SPEAKING_MIN_BAR_HEIGHT}px` }}
                />
              ) : (
                <div
                  key={bar.id}
                  className={cn(
                    // Blue also while muted; muted, the bars lie flat.
                    "w-[3px] rounded-full bg-theme-blue-05",
                    !isMuted && "animate-waveform"
                  )}
                  style={{
                    height: isMuted ? "2px" : `${bar.baseHeight}px`,
                    animationDelay: isMuted ? undefined : `${bar.delay}s`,
                  }}
                />
              )
            )}
          </div>
        ) : (
          <div className="flex-1 flex items-center justify-between h-4 overflow-hidden">
            {barHeights.map((height, i) => (
              <div
                key={i}
                className="w-[1.5px] bg-text-03 rounded-full shrink-0 transition-[height] duration-75"
                style={{ height: `${height}px` }}
              />
            ))}
          </div>
        )}

        {/* The controls, 0.5rem from the bars and none between them. */}
        <Section
          flexDirection="row"
          alignItems="center"
          gap={0}
          width="fit"
          height="fit"
        >
          {!speaking && (
            <div className="px-1">
              <Text font="secondary-mono" color="text-03">
                {formattedTime}
              </Text>
            </div>
          )}

          {onMuteToggle &&
            (speaking ? (
              <Button
                icon={isMuted ? SvgVolumeOff : SvgVolume}
                onClick={onMuteToggle}
                prominence="tertiary"
                size="sm"
                tooltip={isMuted ? "Unmute" : "Mute"}
              />
            ) : (
              <Button
                icon={isMuted ? SvgMicrophoneOff : SvgMicrophone}
                onClick={onMuteToggle}
                prominence="tertiary"
                size="sm"
                aria-label={isMuted ? "Unmute microphone" : "Mute microphone"}
              />
            ))}
          {speaking && onStop && (
            <Button
              icon={SvgStop}
              onClick={onStop}
              variant="danger"
              prominence="tertiary"
              size="sm"
              tooltip={stopLabel}
            />
          )}
        </Section>
      </Section>
    </Card>
  );
}

export default Waveform;
