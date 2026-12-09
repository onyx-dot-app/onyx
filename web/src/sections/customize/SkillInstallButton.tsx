"use client";

import { useTranslations } from "next-intl";
import type { InstallState } from "@/lib/customize/catalog";
import type { PluginEnablement } from "@/lib/skills/hooks";
import type { Skill } from "@/lib/skills/types";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";

interface SkillInstallButtonProps {
  skill: Skill;
  /** `skillInstallState` of the skill as the page shows it. */
  state: InstallState;
  enablement: PluginEnablement;
  /** Replaces turning the skill off, for example with a delete. */
  onUninstall?: () => void;
  /** On a plugin's skill: the button acts on the whole plugin and says so. */
  plugin?: boolean;
}

/** Whether the button is Uninstall: the skill is on and the user can turn
 * it off. A page that offers Uninstall elsewhere, such as in its menu, does
 * so only when this is false. */
export function buttonUninstalls(state: InstallState): boolean {
  return state === "installed";
}

/** Install or Uninstall for a skill or plugin. Any other state has no
 * button: the header's badge or the facts say why. */
export default function SkillInstallButton({
  skill,
  state,
  enablement,
  onUninstall,
  plugin = false,
}: SkillInstallButtonProps) {
  const t = useTranslations("customize.skills.menu");
  const installed = buttonUninstalls(state);
  if (!installed && state !== "install") return null;
  return (
    <InstallToggleButton
      installed={installed}
      // The page heading names the plugin, so the label stays short.
      label={
        plugin ? t(installed ? "uninstallPlugin" : "installPlugin") : undefined
      }
      disabled={enablement.isPending(skill.id)}
      onClick={() =>
        installed && onUninstall
          ? onUninstall()
          : void enablement.setEnabled(skill, !installed)
      }
    />
  );
}
