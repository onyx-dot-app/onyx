"use client";

import { useTranslations } from "next-intl";
import type { DropdownMenuItem, DropdownView } from "@opal/components";
import {
  SvgArrowUpRight,
  SvgCheck,
  SvgChevronLeft,
  SvgHistory,
  SvgLink,
  SvgShare,
  SvgUploadCloud,
  SvgUsers,
  SvgXCircle,
} from "@opal/icons";
import { toast } from "@opal/layouts";
import { copyText } from "@opal/utils";
import { updatePluginShares } from "@/lib/skills/api";
import {
  useInstallationPolicyCopy,
  useRefreshPluginLists,
  useSkillLimitCopy,
} from "@/lib/skills/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import {
  canManageSkill,
  canShareSkill,
  companyPolicyLevels,
} from "@/lib/skills/sharing";
import { isCustomSkill } from "@/lib/plugins/directory";
import type {
  CustomSkill,
  Skill,
  SkillInstallationPolicy,
} from "@/lib/skills/types";
import { Permission } from "@/lib/types";

interface AdminRowMenuOptions {
  /** The plugin of a row that is one skill of a plugin. That row only opens. */
  pluginOf: (skill: Skill) => string | null;
  onOpen: (skill: Skill) => void;
  onShare: (skill: CustomSkill) => void;
  onDelete: (skill: CustomSkill) => void;
  /** Opens the upload of a new version. Left out, the menu has no such row. */
  onUploadVersion?: (skill: CustomSkill) => void;
  /** Opens the versions of the row. Left out, the menu has no such row. */
  onOpenVersions?: (skill: CustomSkill) => void;
  /** The address of the row's page for a member, for Copy link. */
  memberHref: (skill: Skill) => string;
}

/** The "…" menu of a row of an admin table of skills or plugins. */
export function useAdminRowMenu({
  pluginOf,
  onOpen,
  onShare,
  onDelete,
  onUploadVersion,
  onOpenVersions,
  memberHref,
}: AdminRowMenuOptions): (skill: Skill) => DropdownMenuItem[] {
  const t = useTranslations("skills.adminTable");
  const menuCopy = useTranslations("customize.skills.menu");
  const policyCopy = useInstallationPolicyCopy();
  const { describeError } = useSkillLimitCopy();
  const refresh = useRefreshPluginLists();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );

  async function setDefaultAccess(
    skill: CustomSkill,
    policy: SkillInstallationPolicy | null
  ): Promise<void> {
    try {
      await updatePluginShares(skill.id, { installation_policy: policy });
    } catch (error) {
      toast.error(
        describeError(error, t("defaultAccess.failed", { name: skill.name }))
      );
      return;
    }
    toast.success(t("defaultAccess.saved", { name: skill.name }));
    refresh();
  }

  function defaultAccessView(skill: CustomSkill): DropdownView {
    const inherit = {
      scope: "skill" as const,
      policy: skill.default_installation_policy,
    };
    const choices: (SkillInstallationPolicy | null)[] = [
      null,
      ...companyPolicyLevels(
        skill.public_permission !== null,
        skill.installation_policy
      ),
    ];
    return {
      items: [
        {
          kind: "action",
          id: "back",
          pinned: true,
          icon: SvgChevronLeft,
          title: t("defaultAccess.title"),
          onSelect: (views) => views.pop(),
        },
        ...choices.map(
          (policy): DropdownMenuItem => ({
            kind: "action",
            id: `access-${policy ?? "inherit"}`,
            icon: policy === skill.installation_policy ? SvgCheck : undefined,
            title: policyCopy.label(policy, inherit),
            description: policyCopy.description(policy),
            onSelect: () => void setDefaultAccess(skill, policy),
          })
        ),
      ],
    };
  }

  async function copyLink(skill: Skill): Promise<void> {
    await copyText(new URL(memberHref(skill), window.location.origin).href);
    toast.success(t("copyLink.copied"));
  }

  return (skill) => {
    const open: DropdownMenuItem = {
      kind: "action",
      id: "open",
      icon: SvgArrowUpRight,
      title: t("viewDetails"),
      onSelect: () => onOpen(skill),
    };
    // A built-in and a skill of a plugin change on their own pages.
    if (!isCustomSkill(skill) || pluginOf(skill) !== null) return [open];
    const manages = canManageSkill(skill);
    const items: DropdownMenuItem[] = [open];
    // A synced plugin gets its versions from its repository.
    if (onUploadVersion && manages && !skill.content_locked)
      items.push({
        kind: "action",
        id: "upload-version",
        icon: SvgUploadCloud,
        title: t("uploadVersion"),
        onSelect: () => onUploadVersion(skill),
      });
    if (onOpenVersions && manages)
      items.push({
        kind: "action",
        id: "versions",
        icon: SvgHistory,
        title: t("versionHistory"),
        onSelect: () => onOpenVersions(skill),
      });
    const effective =
      skill.installation_policy ?? skill.default_installation_policy;
    if (isOrganizationManager && manages)
      items.push({
        kind: "action",
        id: "default-access",
        icon: SvgUsers,
        title: t("defaultAccess.title"),
        description:
          effective === null ? undefined : policyCopy.label(effective),
        onSelect: (views) => views.push(defaultAccessView(skill)),
      });
    if (canShareSkill(skill))
      items.push({
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("share"),
        onSelect: () => onShare(skill),
      });
    items.push({
      kind: "action",
      id: "copy-link",
      icon: SvgLink,
      title: t("copyLink.label"),
      onSelect: () => void copyLink(skill),
    });
    items.push({
      kind: "group",
      items: [
        {
          kind: "action",
          id: "delete",
          icon: SvgXCircle,
          title: menuCopy("uninstall"),
          danger: true,
          disabled: !skill.can_delete,
          onSelect: () => onDelete(skill),
        },
      ],
    });
    return items;
  };
}
