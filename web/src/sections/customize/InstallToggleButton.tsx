"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import type { RichStr } from "@opal/types";

interface InstallToggleButtonProps {
  installed: boolean;
  onClick: () => void;
  disabled?: boolean;
  /** The visible label, when Install or Uninstall alone is not enough. */
  label?: string | RichStr;
  /** The accessible name, when the visible label needs the item's name. */
  ariaLabel?: string;
}

/** The Install or Uninstall button of every Customize page: Install is
 * primary, and Uninstall is a red secondary button. */
export default function InstallToggleButton({
  installed,
  onClick,
  disabled,
  label,
  ariaLabel,
}: InstallToggleButtonProps) {
  const t = useTranslations("customize.skills.menu");
  return (
    <Button
      variant={installed ? "danger" : "default"}
      prominence={installed ? "secondary" : "primary"}
      disabled={disabled}
      aria-label={ariaLabel}
      onClick={onClick}
    >
      {label ?? (installed ? t("uninstall") : t("install"))}
    </Button>
  );
}
