"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";

interface InstallToggleButtonProps {
  installed: boolean;
  onClick: () => void;
  disabled?: boolean;
  /** The accessible name, when the visible label needs the item's name. */
  ariaLabel?: string;
  /** Replaces "Uninstall" for an item that is removed, not uninstalled. */
  uninstallLabel?: string;
}

/** The Install or Uninstall button of every Customize page: Install is
 * primary, and Uninstall is a red secondary button. */
export default function InstallToggleButton({
  installed,
  onClick,
  disabled,
  ariaLabel,
  uninstallLabel,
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
      {installed ? (uninstallLabel ?? t("uninstall")) : t("install")}
    </Button>
  );
}
