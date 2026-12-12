"use client";

import { IconLoader } from "@opal/loaders";
import { Fragment } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { ContentAction } from "@opal/layouts";
import {
  SvgSettings,
  SvgPlug,
  SvgActions,
  SvgUsers,
  SvgUserKey,
  SvgSlack,
  SvgPlusCircle,
  SvgUserManage,
  SvgBarChart,
  SvgHistory,
  SvgKey,
  SvgShield,
  SvgCpu,
  SvgFiles,
  SvgLinkedDots,
  SvgCreateAgent,
  SvgManageAgent,
  SvgPackage,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { InputSwitch, Divider, Card } from "@opal/components";
import { Section } from "@opal/layouts";
import { Collapsible } from "@opal/components";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { PermissionRegistryEntry } from "@/views/admin/GroupsPage/types";

// Icon mapping — the only permission metadata kept in the frontend.
// `id` keys must match the backend PERMISSION_REGISTRY entries.
const ICON_MAP: Record<string, IconFunctionComponent> = {
  manage_llms: SvgCpu,
  manage_connectors: SvgLinkedDots,
  manage_document_sets: SvgFiles,
  manage_actions: SvgActions,
  create_integrations: SvgPlug,
  create_plugins: SvgPackage,
  manage_groups: SvgUsers,
  manage_service_accounts: SvgUserKey,
  manage_bots: SvgSlack,
  create_agents: SvgCreateAgent,
  manage_agents: SvgManageAgent,
  view_agent_analytics: SvgBarChart,
  view_query_history: SvgHistory,
  create_user_access_token: SvgKey,
};

interface GroupPermissionsSectionProps {
  enabledPermissions: Set<string>;
  onPermissionsChange: (permissions: Set<string>) => void;
  // A seeded default group only offers the rows the backend marks for it.
  isDefaultGroup?: boolean;
}

function GroupPermissionsSection({
  enabledPermissions,
  onPermissionsChange,
  isDefaultGroup = false,
}: GroupPermissionsSectionProps) {
  const t = useTranslations("admin.groups");
  const { data: fullRegistry, isLoading } = useSWR<PermissionRegistryEntry[]>(
    SWR_KEYS.permissionRegistry,
    errorHandlingFetcher
  );
  const registry = isDefaultGroup
    ? fullRegistry?.filter((entry) => entry.default_group_toggleable)
    : fullRegistry;

  function isRowEnabled(entry: PermissionRegistryEntry): boolean {
    return entry.permissions.every((p) => enabledPermissions.has(p));
  }

  function handleToggle(entry: PermissionRegistryEntry, checked: boolean) {
    const next = new Set(enabledPermissions);
    for (const perm of entry.permissions) {
      if (checked) {
        next.add(perm);
      } else {
        next.delete(perm);
      }
    }
    onPermissionsChange(next);
  }

  return (
    <Collapsible
      title={t("permissions.section.title")}
      description={t("permissions.section.description")}
    >
      {isLoading || !registry ? (
        <IconLoader />
      ) : (
        <Card border="solid" rounding={4}>
          <Section alignItems="start" height="fit">
            {registry.map((entry, index) => {
              const prevGroup =
                index > 0 ? registry[index - 1]!.group : entry.group;
              const icon = ICON_MAP[entry.id] ?? SvgShield;
              return (
                <Fragment key={entry.id}>
                  {index > 0 && entry.group !== prevGroup && (
                    <Divider paddingParallel={0} paddingPerpendicular={0} />
                  )}
                  <ContentAction
                    font="main-ui-action"
                    icon={icon}
                    title={entry.display_name}
                    description={entry.description}
                    padding={1}
                    rightChildren={
                      <InputSwitch
                        aria-label={entry.display_name}
                        checked={isRowEnabled(entry)}
                        onCheckedChange={(checked: boolean) =>
                          handleToggle(entry, checked)
                        }
                      />
                    }
                  />
                </Fragment>
              );
            })}
          </Section>
        </Card>
      )}
    </Collapsible>
  );
}

export default GroupPermissionsSection;
