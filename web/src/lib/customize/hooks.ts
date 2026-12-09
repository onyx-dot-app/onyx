import { useCallback, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import type { CustomizePanel } from "@/lib/customize/paths";
import { memberPluginEntries, panelShowsSkill } from "@/lib/plugins/directory";
import type { Skill } from "@/lib/skills/types";
import { useUser } from "@/providers/UserProvider";

/** The panel that the current page sits in. */
export function usePanel(): CustomizePanel {
  return usePathname().startsWith("/admin") ? "admin" : "customize";
}

/** The plugins that a panel lists, from the user's skills. */
export function usePluginEntries(panel: CustomizePanel) {
  const locale = useLocale();
  const { user } = useUser();
  const skills = useUserSkills();
  const userEmail = user?.email ?? null;
  const entries = useMemo(
    () =>
      memberPluginEntries(
        (skills.data?.customs ?? []).filter(
          (skill) => skill.kind === "plugin" && panelShowsSkill(skill, panel)
        ),
        userEmail,
        locale
      ),
    [skills.data, panel, userEmail, locale]
  );
  return { skills, entries, userEmail };
}

/** A skill's shown name: a built-in has a translated name in place of its
 * name, which is its stable built-in id (its `id` differs per deployment). */
export function useSkillName(): (
  skill: Pick<Skill, "source" | "id" | "name">
) => string {
  const t = useTranslations("customize.builtinNames");
  return useCallback(
    (skill) =>
      skill.source === "builtin" && skill.name === "pptx"
        ? t("pptx")
        : skill.name,
    [t]
  );
}
