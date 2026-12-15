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
import { pluginHref, skillHref } from "@/lib/customize/paths";
import { updatePluginShares } from "@/lib/skills/api";
import {
  useInstallationPolicyCopy,
  useRefreshPluginLists,
  useSkillLimitCopy,
  type PluginNoun,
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
  noun: PluginNoun;
  /** The plugin of a row that is one skill of a plugin. That row only opens. */
  pluginOf: (skill: Skill) => string | null;
  onOpen: (skill: Skill) => void;
  onShare: (skill: CustomSkill) => void;
  onDelete: (skill: CustomSkill) => void;
  /** Opens the upload of a new version. Left out, the menu has no such item. */
  onUploadVersion?: (skill: CustomSkill) => void;
  /** Opens the versions of the row. Left out, the menu has no such item. */
  onOpenVersions?: (skill: CustomSkill) => void;
}

/** The "…" menu of a row of an admin table of skills or plugins. */
export function useAdminRowMenu({
  noun,
  pluginOf,
  onOpen,
  onShare,
  onDelete,
  onUploadVersion,
  onOpenVersions,
}: AdminRowMenuOptions): (skill: Skill) => DropdownMenuItem[] {
  const t = useTranslations("skills.adminTable");
  const menuCopy = useTranslations("customize.skills.menu");
  const shareCopy = useTranslations("skills.modals.share");
  const policyCopy = useInstallationPolicyCopy();
  const { describeError } = useSkillLimitCopy();
  const refresh = useRefreshPluginLists();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );

  async function setInstallation(
    skill: CustomSkill,
    policy: SkillInstallationPolicy | null
  ): Promise<void> {
    if (policy === skill.installation_policy) return;
    try {
      await updatePluginShares(skill.id, { installation_policy: policy });
    } catch (error) {
      toast.error(
        describeError(error, t("installation.failed", { name: skill.name }))
      );
      return;
    }
    toast.success(t("installation.saved", { name: skill.name }));
    refresh();
  }

  function installationView(skill: CustomSkill): DropdownView {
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
          icon: SvgChevronLeft,
          title: shareCopy("installation.title"),
          onSelect: (views) => views.pop(),
        },
        ...choices.map(
          (policy): DropdownMenuItem => ({
            kind: "action",
            id: `installation-${policy ?? "inherit"}`,
            icon: policy === skill.installation_policy ? SvgCheck : undefined,
            title: policyCopy.label(policy, inherit),
            description: policyCopy.description(policy),
            onSelect: () => void setInstallation(skill, policy),
          })
        ),
      ],
    };
  }

  async function copyLink(skill: Skill): Promise<void> {
    const href = noun === "plugin" ? pluginHref(skill.id) : skillHref(skill.id);
    try {
      await copyText(new URL(href, window.location.origin).href);
    } catch {
      toast.error(t("copyLink.failed"));
      return;
    }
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
    // A built-in cannot change, and a plugin's skill changes with its plugin.
    if (!isCustomSkill(skill) || pluginOf(skill) !== null) return [open];
    const manages = canManageSkill(skill);
    const shares = canShareSkill(skill);
    const effective =
      skill.installation_policy ?? skill.default_installation_policy;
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
    // The server takes no install setting for a personal marketplace's plugin.
    if (isOrganizationManager && shares)
      items.push({
        kind: "action",
        id: "installation",
        icon: SvgUsers,
        title: shareCopy("installation.title"),
        description:
          effective === null ? undefined : policyCopy.label(effective),
        onSelect: (views) => views.push(installationView(skill)),
      });
    if (shares)
      items.push({
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("share"),
        onSelect: () => onShare(skill),
      });
    items.push(
      {
        kind: "action",
        id: "copy-link",
        icon: SvgLink,
        title: t("copyLink.label"),
        onSelect: () => void copyLink(skill),
      },
      {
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
      }
    );
    return items;
  };
}
