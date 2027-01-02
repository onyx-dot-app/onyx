"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { IconLoader } from "@opal/loaders";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { HeaderPrimaryAction } from "@/sections/customize/CustomizePanel";

interface HeaderPrimaryButtonProps {
  action: HeaderPrimaryAction;
  /** A plain secondary, as another button is the page's main action. */
  secondary?: boolean;
}

/** The rightmost button of every page header. A list page's action and a
 * toggle that is off (Enable, Connect) are primary; a toggle that is on
 * (Disable, Disconnect) is a plain secondary. In flight, the button keeps
 * the label and look of the action that was clicked, shows its loader and
 * ignores clicks, so it does not flash. */
export default function HeaderPrimaryButton({
  action: { focusRef, pending, tooltip, onClick, ...kind },
  secondary = false,
}: HeaderPrimaryButtonProps) {
  const t = useTranslations("customize.catalog.placement.actions");
  const toggledOn = "on" in kind && kind.on;
  // An optimistic update turns the toggle as the request starts. The button
  // shows the state from before it until the request ends.
  const [restingOn, setRestingOn] = useState(toggledOn);
  if (!pending && restingOn !== toggledOn) setRestingOn(toggledOn);
  const on = pending ? restingOn : toggledOn;
  const label =
    "on" in kind
      ? on
        ? (kind.onLabel ?? t("disable"))
        : (kind.offLabel ?? t("enable"))
      : kind.label;
  const ariaLabel =
    "on" in kind ? (on ? kind.onAriaLabel : kind.offAriaLabel) : kind.ariaLabel;
  return (
    <span ref={focusRef} className="contents">
      <Button
        prominence={on || secondary ? "secondary" : "primary"}
        // A labeled button has no icon; only the loader shows in flight.
        icon={pending ? IconLoader : undefined}
        // The loader's own name never joins the button's.
        aria-label={ariaLabel ?? toPlainString(label)}
        aria-busy={pending || undefined}
        tooltip={tooltip}
        onClick={() => {
          if (!pending) onClick();
        }}
      >
        {label}
      </Button>
    </span>
  );
}
