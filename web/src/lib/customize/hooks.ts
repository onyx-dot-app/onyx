import { useCallback, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import type { CustomizePanel } from "@/lib/customize/paths";
import { memberPluginEntries, panelShowsSkill } from "@/lib/plugins/directory";
import { appType } from "@/lib/integrations/registry";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { Skill } from "@/lib/skills/types";

/** The panel that the current page sits in. */
export function usePanel(): CustomizePanel {
  return usePathname().startsWith("/admin") ? "admin" : "customize";
}

/** The plugins that a panel lists, from the user's skills. */
export function usePluginEntries(panel: CustomizePanel) {
  const locale = useLocale();
  const skills = useUserSkills();
  const entries = useMemo(
    () =>
      memberPluginEntries(
        (skills.data?.customs ?? []).filter(
          (skill) => skill.kind === "plugin" && panelShowsSkill(skill, panel)
        ),
        locale
      ),
    [skills.data, panel, locale]
  );
  return { skills, entries };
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

/** An integration's card line: its own description; else, for one made
 * from a ready-made app, that app's; else its kind and host. Pass only
 * `preset_id` for a ready-made app that nobody added yet. */
export function useIntegrationDescription(): (
  integration: Pick<MemberIntegration, "preset_id"> &
    Partial<
      Pick<
        MemberIntegration,
        "description" | "shape" | "server_url" | "service_urls"
      >
    >
) => string | undefined {
  const t = useTranslations("customize.integrations");
  return (integration) => {
    if (integration.description) return integration.description;
    const app = appType(integration.preset_id);
    if (app !== "CUSTOM") return t(`presetDescriptions.${app}`);
    if (!integration.shape) return undefined;
    const url = integration.server_url ?? integration.service_urls?.[0];
    const host = url && URL.canParse(url) ? new URL(url).host : null;
    const kind = t(`kind.${integration.shape}`);
    return host ? t("kindAt", { kind, host }) : kind;
  };
}
