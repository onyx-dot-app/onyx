"use client";

import { useTranslations } from "next-intl";
import {
  useInstallationMenuItem,
  usePluginBulkSelection,
  type PluginNoun,
  type PluginEnablement,
} from "@/lib/skills/hooks";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type { CustomSkill } from "@/lib/skills/types";
import { skillIcon } from "@/sections/customize/skillIcon";
import BulkSkillSharingModal from "@/sections/modals/skills/BulkSkillSharingModal";
import {
  useBulkActions,
  type BulkActions,
} from "@/sections/customize/useBulkActions";

interface PluginBulkActionsOptions {
  items: readonly CustomSkill[];
  enablement: Pick<PluginEnablement, "isPending" | "enabledOf">;
  noun: PluginNoun;
}

export type PluginBulkActions = BulkActions<CustomSkill>;

/** The bulk toolbar actions, failure report and dialogs for an admin table
 * of skills or plugins. */
export function usePluginBulkActions({
  items,
  enablement,
  noun,
}: PluginBulkActionsOptions): PluginBulkActions {
  const bulkCopy = useTranslations("skills.bulk");
  const pluginNounCopy = useTranslations("plugins.bulk");
  const nounCopy = noun === "plugin" ? pluginNounCopy : bulkCopy;
  const { failuresTitle, ...selection } = usePluginBulkSelection({
    items,
    enablement,
    noun,
  });
  const installationItem = useInstallationMenuItem();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  return useBulkActions({
    selection,
    failuresTitle,
    deleteCopy: {
      oneTitle: (name) => nounCopy("deleteOneTitle", { name }),
      oneDescription: nounCopy("deleteOneDescription"),
      title: (count) => nounCopy("deleteTitle", { count }),
      description: (count) => nounCopy("deleteDescription", { count }),
    },
    canDelete: (item) => item.can_delete,
    icon: skillIcon,
    sharing: (props) => (
      <BulkSkillSharingModal nounCopy={nounCopy} {...props} />
    ),
    // As on a row: only an organization manager sets the install setting.
    leadingItems: (selected, { canShare, share }) =>
      isOrganizationManager
        ? [
            installationItem(selected, {
              disabled: !canShare,
              onSelect: (policy) => share({ installation_policy: policy }),
            }),
          ]
        : [],
  });
}
