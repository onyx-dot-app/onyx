"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { IconLoader } from "@opal/loaders";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import type { HeaderPrimaryAction } from "@/sections/customize/CustomizePanel";

interface HeaderPrimaryButtonProps {
  action: HeaderPrimaryAction;
}

/** The rightmost button of every page header. A list page's action and a
 * toggle that is off (Install, Connect) are primary; a toggle that is on
 * (Uninstall, Disconnect) is a plain secondary. In flight, the button keeps
 * its look, shows its loader and ignores clicks, so it does not flash. */
export default function HeaderPrimaryButton({
  action: { focusRef, pending, ariaLabel, tooltip, onClick, ...kind },
}: HeaderPrimaryButtonProps) {
  const t = useTranslations("customize.skills.menu");
  const on = "on" in kind && kind.on;
  const label =
    "on" in kind
      ? kind.on
        ? (kind.onLabel ?? t("uninstall"))
        : (kind.offLabel ?? t("install"))
      : kind.label;
  return (
    <span ref={focusRef} className="contents">
      <Button
        prominence={on ? "secondary" : "primary"}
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
