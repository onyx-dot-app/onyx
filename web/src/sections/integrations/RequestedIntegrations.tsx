"use client";

import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  MessageCard,
  Text,
  type SearchableTableSearch,
  type TableColumn,
} from "@opal/components";
import { IllustrationContent, Section } from "@opal/layouts";
import { SvgMoreHorizontal, SvgPlus } from "@opal/icons";
import { SvgUnPlugged } from "@opal/illustrations";
import { useNavigation } from "@opal/navigation";
import { newIntegrationHref } from "@/lib/customize/paths";
import { useRequestedIntegrations } from "@/lib/integrations/hooks";
import type { RequestedServer } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { needTransport } from "@/lib/plugins/needs";
import { Permission } from "@/lib/types";
import AdminTable, { AdminNameCell } from "@/sections/customize/AdminTable";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

interface RequestedServers {
  /** The servers that match the search. */
  servers: RequestedServer[];
  /** All the servers, for the pill. */
  total: number;
  /** The list failed to load, so an empty list says nothing. */
  failed: boolean;
  retry: () => void;
}

/** The MCP servers the organization's plugins need and no integration
 * serves, matching the page search. */
export function useRequestedServers(search: string): RequestedServers {
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const { data, error, mutate } = useRequestedIntegrations(isGlobalHolder);
  return {
    servers: (data ?? []).filter((server) =>
      `${server.name} ${server.url}`.toLocaleLowerCase().includes(search)
    ),
    total: data?.length ?? 0,
    failed: error !== undefined,
    retry: () => void mutate(),
  };
}

interface RequestedIntegrationsProps {
  requested: RequestedServers;
  /** The page's search bar, shared with the integrations table. */
  search: SearchableTableSearch;
}

/** The Requested pill of the admin Integrations page: each needed server in
 * the same table as the integrations. A row, or its menu, opens the add form
 * filled in for the server. */
export default function RequestedIntegrations({
  requested,
  search,
}: RequestedIntegrationsProps) {
  const t = useTranslations("admin.integrations.requested");
  const columnCopy = useTranslations("admin.integrations.columns");
  const needCopy = useTranslations("plugins.needs");
  const menuCopy = useTranslations("skills.adminTable");
  const navigation = useNavigation();

  function add(server: RequestedServer) {
    navigation.go(
      newIntegrationHref(
        {
          name: server.name,
          serverUrl: server.url,
          transport: needTransport(server),
          forOrganization: true,
        },
        true
      )
    );
  }

  const columns: TableColumn<RequestedServer>[] = [
    {
      kind: "data",
      field: "name",
      title: columnCopy("name"),
      weight: 60,
      truncate: true,
      cell: (name, server) => (
        <AdminNameCell
          icon={integrationLogo({
            name,
            shape: "mcp_server",
            preset_id: null,
            server_url: server.url,
          })}
          title={name}
          description={server.url}
        />
      ),
    },
    {
      kind: "display",
      id: "usedBy",
      title: t("usedBy"),
      width: { weight: 30 },
      cell: (server) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {t("plugins", {
            name: server.plugins[0]?.name ?? "",
            others: server.plugins.length - 1,
          })}
        </Text>
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      cell: (server) => (
        <Section
          width="auto"
          height="auto"
          onClick={(event) => event.stopPropagation()}
        >
          <Dropdown align="end" width={40}>
            <Dropdown.Trigger asChild>
              <Button
                size="sm"
                prominence="tertiary"
                icon={SvgMoreHorizontal}
                aria-label={menuCopy("menu", { name: server.name })}
                tooltip={menuCopy("menu", { name: server.name })}
              />
            </Dropdown.Trigger>
            <Dropdown.Data
              label={menuCopy("menu", { name: server.name })}
              items={[
                {
                  kind: "action",
                  id: "add",
                  icon: SvgPlus,
                  title: needCopy("add.label"),
                  onSelect: () => add(server),
                },
              ]}
            />
          </Dropdown>
        </Section>
      ),
    },
  ];

  return (
    <AdminTable
      label={t("title")}
      items={requested.servers}
      columns={columns}
      getRowId={(server) => server.url}
      onRowClick={add}
      getRowLabel={(server) => needCopy("add.ariaLabel", { name: server.name })}
      search={search}
      emptyState={
        requested.failed ? (
          <Section gap={2} height="auto">
            <MessageCard variant="error" title={t("loadFailed")} />
            <Button prominence="secondary" onClick={requested.retry}>
              {t("retry")}
            </Button>
          </Section>
        ) : (
          <IllustrationContent
            illustration={SvgUnPlugged}
            title={t("title")}
            description={t("description")}
          />
        )
      }
    />
  );
}
