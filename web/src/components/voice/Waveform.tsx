"use client";

import { useEffect, useState, useMemo, useRef } from "react";
import { useTranslations } from "next-intl";
import { cn } from "@opal/utils";
import { formatElapsedTime } from "@/lib/dateUtils";
import { readLevel } from "@/lib/voice/levelMeter";
import { Button, Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgStop, SvgVolume, SvgVolumeOff } from "@opal/icons";

const MAX_BAR_HEIGHT = 16;
// A bar and its gap: 3px + 2px. The row holds as many whole bars as fit.
const BAR_PITCH = 5;
const BAR_GAP = 2;
// A live bar is never shorter than it is wide, so it stays a pill.
const MIN_BAR_HEIGHT = 3;

interface WaveformProps {
  /** Visual style and behavior variant */
  variant: "speaking" | "recording";
  /** Whether the waveform is actively animating */
  isActive: boolean;
  /** Whether audio is muted */
  isMuted?: boolean;
  /** Current microphone audio level (0-1), only used for recording variant */
  audioLevel?: number;
  /** Mutes the read-aloud audio: the speaking variant's mute button */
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
  const audioLevelRef = useRef(audioLevel);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- passes the current recording level to the animation frame callback
  useEffect(() => {
    audioLevelRef.current = audioLevel;
  }, [audioLevel]);
  const isMutedRef = useRef(isMuted);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- passes the current mute state to the animation frame callback
  useEffect(() => {
    isMutedRef.current = isMuted;
  }, [isMuted]);
  const speaking = variant === "speaking";

  // The bars fill the row's width, whole bars only.
  const [barCount, setBarCount] = useState(0);
  const rowRef = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- observes the active waveform row to size the set of bars
  useEffect(() => {
    const element = rowRef.current;
    if (!isActive || element === null) return;
    const observer = new ResizeObserver(([entry]) => {
      const width = entry?.contentRect.width ?? 0;
      setBarCount(Math.max(0, Math.floor((width + BAR_GAP) / BAR_PITCH)));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [isActive]);
  const bars = useMemo(() => {
    return Array.from({ length: barCount }, (_, i) => ({
      id: i,
      baseHeight: Math.sin(i * 0.4) * 5 + 8,
      delay: i * 0.025,
    }));
  }, [barCount]);

  // Live: the bars scroll a loudness, 0 to 1: the microphone's while
  // recording, the read-aloud audio's while speaking. Speaking without a tap
  // on the audio, they animate instead.
  const barRefs = useRef<(HTMLDivElement | null)[]>([]);
  const levelsRef = useRef<number[]>([]);
  const [isLive, setIsLive] = useState(!speaking);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- animates the waveform bars with the browser frame loop
  useEffect(() => {
    if (!isActive) return;
    let frame = 0;
    let lastPush = 0;
    let live = !speaking;
    const tick = (timestamp: number) => {
      frame = requestAnimationFrame(tick);
      if (timestamp - lastPush < 50) return;
      lastPush = timestamp;
      const level = speaking ? readLevel() : audioLevelRef.current;
      // A stop releases the tap before the card's exit ends: the bars then
      // keep their last heights, never the animation again.
      if (level === null) return;
      if (!live) {
        live = true;
        setIsLive(true);
      }
      const levels = levelsRef.current;
      levels.push(isMutedRef.current ? 0 : level);
      // Unmounted bars leave null slots behind; only mounted ones count.
      const mounted = barRefs.current.filter(
        (bar): bar is HTMLDivElement => bar !== null
      );
      if (levels.length > mounted.length)
        levels.splice(0, levels.length - mounted.length);
      // The newest level is the last bar; older ones scroll left.
      const offset = mounted.length - levels.length;
      mounted.forEach((bar, index) => {
        const value = levels[index - offset] ?? 0;
        bar.style.height = `${
          MIN_BAR_HEIGHT + value * (MAX_BAR_HEIGHT - MIN_BAR_HEIGHT)
        }px`;
      });
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [speaking, isActive]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- runs the elapsed time timer while recording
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
        {/* Fills the row with whole bars, so none is cut at the ends. */}
        <div
          ref={rowRef}
          className="flex-1 min-w-0 flex items-center gap-[2px] h-4"
        >
          {bars.map((bar, index) =>
            isLive ? (
              <div
                key={bar.id}
                ref={(element) => {
                  barRefs.current[index] = element;
                }}
                // The live loop sets the height.
                className={cn(
                  "w-[3px] shrink-0 rounded-full transition-[height] duration-75",
                  speaking ? "bg-theme-blue-05" : "bg-theme-orange-05"
                )}
                style={{ height: `${MIN_BAR_HEIGHT}px` }}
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

        {/* The controls, 0.5rem from the bars and none between them. */}
        <Section
          flexDirection="row"
          alignItems="center"
          gap={0}
          width="fit"
          height="fit"
        >
          {!speaking && (
            // 0.5rem from the bars: the row's gap; 0.5rem to the card's end.
            <div className="pe-2">
              <Text font="secondary-mono" color="text-03">
                {formattedTime}
              </Text>
            </div>
          )}

          {speaking && onMuteToggle && (
            <Button
              icon={isMuted ? SvgVolumeOff : SvgVolume}
              onClick={onMuteToggle}
              prominence="tertiary"
              size="sm"
              tooltip={isMuted ? "Unmute" : "Mute"}
            />
          )}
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
