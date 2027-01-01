import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSlider, Text } from "@opal/components";
import { SvgPlay, SvgPause } from "@opal/icons";

interface PlaybackProps {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  duration: number;
  display: string;
  onChange: (n: number) => void;
  busy: boolean;
  epoch: number;
}

export function Playback({
  label,
  value,
  min,
  max,
  step,
  duration,
  display,
  onChange,
  busy,
  epoch,
}: PlaybackProps) {
  const t = useTranslations("devMode");
  const root = useRef<HTMLDivElement>(null);
  const [run, start] = useState<{ from: number; epoch: number } | null>(null);
  const playing = run !== null && run.epoch === epoch;
  const advance = useEffectEvent((next: number) => {
    if (busy) return false;
    if (value !== next) onChange(next);
    if (next === max) start(null);
    return true;
  });
  useEffect(() => {
    if (!run || run.epoch !== epoch) return;
    const node = root.current;
    const pause = () => start(null);
    const observer =
      typeof IntersectionObserver === "undefined"
        ? null
        : new IntersectionObserver((entries) => {
            if (!entries[0]?.isIntersecting) pause();
          });
    if (node) observer?.observe(node);
    document.addEventListener("visibilitychange", pause);
    let frame = 0,
      last = -Infinity;
    const begin = performance.now();
    const tick = (now: number) => {
      const raw = run.from + ((now - begin) * (max - min)) / duration;
      const next =
        raw >= max
          ? max
          : Math.min(
              max,
              Number(
                (
                  min +
                  Math.floor(Math.max(0, raw - min) / step) * step
                ).toPrecision(12)
              )
            );
      if (now - last >= 1000 / 30 && advance(next)) {
        last = now;
        if (next === max) return;
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
      observer?.disconnect();
      document.removeEventListener("visibilitychange", pause);
    };
  }, [run, epoch, min, max, step, duration]);
  const action = playing ? t("pause") : t("play");
  return (
    <div ref={root} className="dil-playback">
      <Button
        size="sm"
        icon={playing ? SvgPause : SvgPlay}
        tooltip={action}
        aria-label={action}
        prominence="secondary"
        onClick={() => {
          if (playing) {
            start(null);
            return;
          }
          const from = value === max ? min : value;
          if (value !== from) onChange(from);
          start({ from, epoch });
        }}
      />
      <Text font="main-ui-action">{label}</Text>
      <InputSlider
        hideLabels
        aria-label={label}
        formatValue={() => display}
        min={min}
        max={max}
        step={step}
        value={value}
        onValueChange={(n) => {
          start(null);
          onChange(n);
        }}
      />
      <span className="calculator-value font-main-ui-action">{display}</span>
    </div>
  );
}
