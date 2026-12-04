import { useMemo } from "react";
import { useLocale } from "next-intl";
import { usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import type { CustomizePanel } from "@/lib/customize/paths";
import { memberPluginEntries, panelShowsSkill } from "@/lib/plugins/directory";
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
