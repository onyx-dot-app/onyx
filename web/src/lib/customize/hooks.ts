import { useCallback, useMemo } from "react";
import { useLocale, useTranslations } from "next-intl";
import type { DropdownAction } from "@opal/components";
import {
  SvgOrganization,
  SvgPackage,
  SvgSettings,
  SvgShare,
  SvgTrash,
  SvgXCircle,
} from "@opal/icons";
import { useNavigation, usePathname } from "@opal/navigation";
import useUserSkills from "@/hooks/useUserSkills";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  adminSkillHref,
  marketplacesHref,
  pluginHref,
  type CustomizePanel,
  type CustomizeTab,
  type PluginPagePath,
} from "@/lib/customize/paths";
import {
  isOrganizationSource,
  type Placement,
} from "@/lib/customize/placement";
import { useMarketplaces } from "@/lib/marketplaces/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { hasPermission } from "@/lib/permissions/utils";
import { useCanCreatePlugins } from "@/lib/plugins/hooks";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import {
  isCustomSkill,
  memberPluginEntries,
  panelPluginSkills,
} from "@/lib/plugins/directory";
import type { PluginEnablement } from "@/lib/skills/hooks";
import { canShareSkill } from "@/lib/skills/sharing";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { CustomSkill, Skill } from "@/lib/skills/types";

/** True when Customize shows only the Agents catalog: for a guest, and until
 * the user loads, since the other tabs send a guest to sign in. */
export function useAgentsOnlyCustomize(): boolean {
  const { user, userResolution } = useUser();
  return !!user?.is_anonymous_user || userResolution === "loading";
}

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

const BUILT_IN_NAME_KEYS = new Map<string, "pptx" | "hostedPage">([
  ["pptx", "pptx"],
  ["artifact", "hostedPage"],
]);

/** A skill's shown name: a built-in has a translated name in place of its
 * name, which is its built-in id. */
export function useSkillName(): (
  skill: Pick<Skill, "source" | "id" | "name">
) => string {
  const t = useTranslations("customize.builtinNames");
  return useCallback(
    (skill) => {
      const key =
        skill.source === "builtin"
          ? BUILT_IN_NAME_KEYS.get(skill.name)
          : undefined;
      return key ? t(key) : skill.name;
    },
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

/** The actions of a skill or plugin that its row's "…" and its page's
 * header share, each null where it does not apply. Labels follow what the
 * user can do on the page an action opens. */
export interface SkillActions {
  /** Share, for the owner or a Can edit user. */
  share: DropdownAction | null;
  /** Move to organization, or Request for organization where publishing
   * needs a review, on the user's private skill. */
  move: DropdownAction | null;
  /** Manage in Admin: the admin entry of an organization skill, or of a
   * custom plugin, the user's own too. A built-in has none: its admin page
   * is read-only. */
  admin: DropdownAction | null;
  /** Where Manage in Admin goes, for the gear of the item's page. */
  adminHref: ReturnType<typeof adminSkillHref> | PluginPagePath | null;
  /** Manage marketplace for a user who manages the item's marketplace,
   * else View marketplace. */
  marketplace: DropdownAction | null;
  /** Disable, or a disabled Disable that says why on a Required item. */
  disable: DropdownAction | null;
  /** Delete, only for the user's Personal item that the server lets them
   * delete; Admin deletes the organization's. */
  delete: DropdownAction | null;
}

interface SkillActionsOptions {
  enablement: Pick<PluginEnablement, "isPending" | "setEnabled">;
  /** Opens the share dialog, preset to the organization for Move. */
  onShare: (skill: CustomSkill, toOrganization: boolean) => void;
  onDelete: (skill: Skill) => void;
}

/** The shared actions of a skill or plugin, from its place. A null place
 * (an item outside Customize) gets Share only. */
export function useSkillActions({
  enablement,
  onShare,
  onDelete,
}: SkillActionsOptions): (
  skill: Skill,
  placement: Placement | null
) => SkillActions {
  const t = useTranslations("customize.catalog.placement");
  const headerCopy = useTranslations("customize.detail.header");
  const shareCopy = useTranslations("skills.modals.share");
  const navigation = useNavigation();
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
    const custom = isCustomSkill(skill) ? skill : null;
    const share: DropdownAction | null =
      custom && canShareSkill(custom)
        ? {
            kind: "action",
            id: "share",
            icon: SvgShare,
            title: t("actions.share"),
            onSelect: () => onShare(custom, false),
          }
        : null;
    if (!placement)
      return {
        share,
        move: null,
        admin: null,
        adminHref: null,
        marketplace: null,
        disable: null,
        delete: null,
      };
    const { source } = placement;
    const listedMarketplace =
      source.kind === "marketplace"
        ? marketplaces.marketplaces?.find((row) => row.id === source.id)
        : undefined;
    const adminHref =
      skill.source !== "custom"
        ? null
        : skill.kind === "plugin"
          ? canOpenPluginsAdmin
            ? pluginHref(skill.id, undefined, "admin")
            : null
          : isOrganizationSource(source) && canOpenAdmin
            ? adminSkillHref(skill.id)
            : null;
    const marketplaceHref =
      listedMarketplace && marketplacesHref("customize", listedMarketplace.id);
    const required = placement.notes.some((note) => note.kind === "required");
    return {
      share,
      move:
        custom &&
        source.kind === "you" &&
        custom.pending_version_number === null &&
        custom.current_version_id !== null &&
        (custom.publish_action === "publish" ||
          custom.publish_action === "review")
          ? {
              kind: "action",
              id: "move",
              icon: SvgOrganization,
              title: shareCopy(
                custom.publish_action === "publish"
                  ? "moveButton.label"
                  : "requestButton.label"
              ),
              // The share dialog holds the organization's access.
              onSelect: () => onShare(custom, true),
            }
          : null,
      admin: adminHref && {
        kind: "action",
        id: "admin",
        icon: SvgSettings,
        title: headerCopy("manageInAdmin"),
        onSelect: () => navigation.go(adminHref),
      },
      adminHref,
      marketplace:
        listedMarketplace && marketplaceHref
          ? {
              kind: "action",
              id: "marketplace",
              icon: SvgPackage,
              title: t(
                listedMarketplace.can_manage
                  ? "links.manageMarketplace"
                  : "links.viewMarketplace"
              ),
              onSelect: () => navigation.go(marketplaceHref),
            }
          : null,
      disable: required
        ? {
            kind: "action",
            id: "required",
            icon: SvgXCircle,
            title: t("actions.disable"),
            disabled: true,
            tooltip: t("requiredByOrganization", {
              kind: skill.kind === "plugin" ? "plugin" : "skill",
            }),
            onSelect: () => undefined,
          }
        : placement.removable
          ? {
              kind: "action",
              id: "disable",
              icon: SvgXCircle,
              title: t("actions.disable"),
              disabled: enablement.isPending(skill.id),
              onSelect: () => void enablement.setEnabled(skill, false),
            }
          : null,
      delete:
        source.kind === "you" && skill.can_delete
          ? {
              kind: "action",
              id: "delete",
              icon: SvgTrash,
              title: t("actions.delete"),
              danger: true,
              onSelect: () => onDelete(skill),
            }
          : null,
    };
  };
}

/**
 * What the user can do from a Customize tab's header: add an item, and open
 * the tab's admin page. The tab's page and the frame that shows while it
 * loads read it here, so both show the same buttons.
 */
export function useCustomizeTabAccess(tab: CustomizeTab) {
  const { isAdmin } = useUser();
  const canCreatePlugins = useCanCreatePlugins();
  // The member add route needs create:integrations outright. A group manager
  // sets up integrations for their groups on the admin page.
  const createIntegrations = usePermissionAuthority(
    Permission.CREATE_INTEGRATIONS
  );
  const manageActions = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  if (tab === "integrations")
    return {
      canAdd: createIntegrations.isGlobalHolder,
      canManage: manageActions.isGlobalHolder || manageActions.isScopedManager,
    };
  return { canAdd: canCreatePlugins, canManage: isAdmin };
}
