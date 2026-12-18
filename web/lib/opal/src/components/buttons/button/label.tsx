"use client";

import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Text,
  type TextColor,
  type TextFont,
} from "@opal/components/text/components";
import type { RichStr } from "@opal/types";
import { cn, prefersReducedMotion } from "@opal/utils";

interface ButtonLabelProps {
  children: string | RichStr;
  font: TextFont;
  /** Defaults to the button's own color. */
  color?: TextColor;
  /** The button's own disabled state, kept once a label change ends. */
  disabled: boolean;
  /** Hide the label below the `md` breakpoint. */
  responsiveHide?: boolean;
}

/** idle → out → resize → in → idle */
type LabelPhase = "idle" | "out" | "resize" | "in";

const STEP_MS = 150;
// Each step waits for `transitionend`; this is the fallback if it never fires.
const FALLBACK_MS = STEP_MS + 100;

function textOf(label: string | RichStr): string {
  return typeof label === "string" ? label : label.raw;
}

/**
 * The label of `Button` and `SelectButton`. When its text changes, the old text fades out, the
 * width adjusts to the new text, then the new text fades in. The button is
 * `aria-disabled` and ignores clicks until the new text starts to fade in.
 * Labels that never change cost nothing: no observer, no measuring.
 */
function ButtonLabel({
  children,
  font,
  color = "inherit",
  disabled,
  responsiveHide = false,
}: ButtonLabelProps) {
  const ref = useRef<HTMLSpanElement>(null);
  // The label on screen: the old text until it has faded out.
  const [shown, setShown] = useState(children);
  const [phase, setPhase] = useState<LabelPhase>("idle");
  const [fromWidth, setFromWidth] = useState(0);
  // The newest label, for steps that finish after a later render.
  const latestRef = useRef(children);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the latest label for the DOM transition fallback timer
  useLayoutEffect(() => {
    latestRef.current = children;
  });

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- measures the outgoing label before animating its width
  useLayoutEffect(() => {
    const changed = textOf(children) !== textOf(shown);
    const sameTextNewKind = !changed && typeof children !== typeof shown;
    if (changed && (phase === "idle" || phase === "in")) {
      const width = ref.current?.getBoundingClientRect().width ?? 0;
      if (width > 0 && !prefersReducedMotion()) {
        setFromWidth(width);
        setPhase("out");
      } else {
        setShown(children);
      }
    } else if (changed && phase === "resize") {
      setFromWidth(ref.current?.getBoundingClientRect().width ?? fromWidth);
      setShown(children);
    } else if (sameTextNewKind && phase !== "out") {
      setShown(children);
    }
  });

  // While the label is stale (fading out, or hidden during the resize), the
  // button must not run an action its label does not show yet. A capture
  // listener on the button stops the click before React's handler sees it,
  // and `aria-disabled` marks the button as unavailable.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- blocks native clicks while the control shows its previous label
  useLayoutEffect(() => {
    if (phase !== "out" && phase !== "resize") return;
    const control = ref.current?.closest("button, a");
    if (!control) return;
    const block = (event: Event) => {
      event.preventDefault();
      event.stopPropagation();
    };
    control.addEventListener("click", block, true);
    control.setAttribute("aria-disabled", "true");
    // React applies the button's own `aria-disabled` after this cleanup, so a
    // `disabled` that changes in the same render still ends correct.
    return () => {
      control.removeEventListener("click", block, true);
      if (!disabled) control.removeAttribute("aria-disabled");
    };
  }, [phase, disabled]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- animates the measured width of the label in the DOM
  useLayoutEffect(() => {
    const label = ref.current;
    if (phase !== "resize" || !label) return;
    label.style.width = "";
    const toWidth = label.getBoundingClientRect().width;
    if (toWidth === fromWidth) {
      setPhase("in");
      return;
    }
    label.style.width = `${fromWidth}px`;
    // The read commits the start width before the transition is set.
    label.getBoundingClientRect();
    label.style.transition = `width ${STEP_MS}ms ease-out`;
    label.style.width = `${toWidth}px`;
    return () => {
      label.style.transition = "";
      label.style.width = "";
    };
  }, [phase, shown, fromWidth]);

  function advance(from: LabelPhase) {
    if (from === "out") {
      setShown(latestRef.current);
      setPhase("resize");
    } else if (from === "resize") {
      setPhase("in");
    } else if (from === "in") {
      setPhase("idle");
    }
  }

  const advanceRef = useRef(advance);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the latest transition callback for the fallback timer
  useLayoutEffect(() => {
    advanceRef.current = advance;
  });
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- starts and clears the fallback timer for each DOM transition step
  useEffect(() => {
    if (phase === "idle") return;
    const fallback = window.setTimeout(
      () => advanceRef.current(phase),
      FALLBACK_MS
    );
    return () => window.clearTimeout(fallback);
  }, [phase, shown]);

  return (
    <span
      ref={ref}
      data-button-label=""
      className={cn(
        "overflow-x-clip whitespace-nowrap transition-opacity duration-150 ease-out motion-reduce:transition-none",
        responsiveHide ? "hidden md:inline-flex" : "inline-flex",
        (phase === "out" || phase === "resize") && "opacity-0"
      )}
      onTransitionEnd={(event) => {
        if (event.target !== event.currentTarget) return;
        const step =
          event.propertyName === "opacity"
            ? phase === "out" || phase === "in"
            : event.propertyName === "width" && phase === "resize";
        if (step) advance(phase);
      }}
    >
      <Text font={font} color={color} wordWrap="whitespace-nowrap">
        {shown}
      </Text>
    </span>
  );
}

export { ButtonLabel, type ButtonLabelProps };
