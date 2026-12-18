import { useCallback, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import { usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  adminSkillHref,
  marketplacesHref,
  pluginHref,
  type CustomizePanel,
  type PluginPagePath,
} from "@/lib/customize/paths";
import type { Placement } from "@/lib/customize/placement";
import { useMarketplaces } from "@/lib/marketplaces/hooks";
import { hasPermission } from "@/lib/permissions/utils";
import { useUser } from "@/providers/UserProvider";
import {
  memberPluginEntries,
  panelPluginSkills,
} from "@/lib/plugins/directory";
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
        panelPluginSkills(skills.data, panel).filter(
          (skill) => skill.kind === "plugin"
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

/** An integration's card line: its own description; else its kind. */
export function useIntegrationDescription(): (
  integration: Pick<MemberIntegration, "description" | "shape">
) => string | undefined {
  const t = useTranslations("customize.integrations");
  return (integration) =>
    integration.description || t(`kind.${integration.shape}`);
}

/** Where a skill's page and row link out, labeled by what the user can do
 * there. Each is null where the user cannot open the page. */
export interface SkillManageLinks {
  /** The skill's marketplace: Manage marketplace for a user who manages it,
   * else View marketplace. */
  marketplace: {
    label: string;
    href: ReturnType<typeof marketplacesHref>;
  } | null;
  /** The admin entry of an organization item, for a user who opens the
   * admin skills or, for a plugin, the admin plugins. A built-in has none:
   * its admin page is read-only. */
  admin: {
    label: string;
    href: ReturnType<typeof adminSkillHref> | PluginPagePath;
  } | null;
  /** Move to organization, or Request for organization where publishing
   * needs a review, on the user's private skill. */
  moveLabel: string | null;
}

/** The link-outs of a skill, as its placement and the user's rights give
 * them. */
export function useSkillManageLinks(): (
  skill: Skill,
  placement: Placement
) => SkillManageLinks {
  const t = useTranslations("customize.catalog.placement.links");
  const { adminCapabilities } = useUser();
  const marketplaces = useMarketplaces();
  const canOpenAdmin = hasPermission(
    adminCapabilities,
    ADMIN_ROUTES.SKILLS.requiredPermission
  );
  const canOpenPluginsAdmin = hasPermission(
    adminCapabilities,
    ADMIN_ROUTES.PLUGINS.requiredPermission
  );
  return (skill, placement) => {
    const { source } = placement;
    const marketplace =
      source.kind === "marketplace"
        ? marketplaces.marketplaces?.find(
            (row) => row.id === skill.marketplace?.id
          )
        : undefined;
    const orgItem =
      source.kind === "organization" ||
      (source.kind === "marketplace" && skill.marketplace?.personal === false);
    return {
      marketplace: marketplace
        ? {
            label: t(
              marketplace.can_manage ? "manageMarketplace" : "viewMarketplace"
            ),
            href: marketplacesHref("customize", marketplace.id),
          }
        : null,
      admin:
        // A plugin is managed in Admin by anyone who can open it, the
        // user's own too: the member page has no editor for it. A built-in's
        // admin page is read-only.
        skill.kind === "plugin"
          ? skill.source === "custom" && canOpenPluginsAdmin
            ? {
                label: t("manageInAdmin"),
                href: pluginHref(skill.id, undefined, "admin"),
              }
            : null
          : orgItem && canOpenAdmin && skill.source === "custom"
            ? { label: t("manageInAdmin"), href: adminSkillHref(skill.id) }
            : null,
      moveLabel:
        source.kind === "you" &&
        skill.pending_version_number === null &&
        skill.current_version_id !== null &&
        (skill.publish_action === "publish" ||
          skill.publish_action === "review")
          ? t(
              skill.publish_action === "publish"
                ? "moveToOrganization"
                : "requestForOrganization"
            )
          : null,
    };
  };
}
