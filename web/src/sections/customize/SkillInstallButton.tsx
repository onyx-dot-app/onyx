"use client";

import { useTranslations } from "next-intl";
import type { BadgeProps } from "@opal/components";
import type { PluginEnablement } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";

interface SkillInstallButtonProps {
  skill: Skill;
  enablement: PluginEnablement;
  /** Replaces turning the skill off, for example with a delete. */
  onUninstall?: () => void;
}

/** Install or Uninstall for a skill or plugin; nothing when the user cannot
 * change it. */
export default function SkillInstallButton({
  skill,
  enablement,
  onUninstall,
}: SkillInstallButtonProps) {
  // A skill the user cannot uninstall shows Required by its description.
  if (!skill.can_toggle) return null;
  const installed = enablement.enabledOf(skill);
  return (
    <InstallToggleButton
      installed={installed}
      disabled={enablement.isPending(skill.id)}
      onClick={() =>
        installed && onUninstall
          ? onUninstall()
          : void enablement.setEnabled(skill, !installed)
      }
    />
  );
}

/** Required, for a skill or plugin the user cannot uninstall. */
export function useRequiredBadge(
  skill: Skill | undefined
): BadgeProps | undefined {
  const t = useTranslations("customize.skills");
  return skill && !skill.can_toggle && skill.required_for_user
    ? { title: t("tag.required"), color: "info" }
    : undefined;
}
