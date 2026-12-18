"use client";

import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { MessageCard, Text, type TableColumn } from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import type { PluginActivityEvent } from "@onyx-ai/shared/api";
import AdminTable from "@/sections/customize/AdminTable";

interface PluginActivityTabProps {
  pluginId: string;
}

export default function PluginActivityTab({
  pluginId,
}: PluginActivityTabProps) {
  const t = useTranslations("plugins.activity");
  const versionCopy = useTranslations("skills.modals.versions");
  const format = useFormatter();
  const { data, error, isLoading } = useSWR<PluginActivityEvent[], Error>(
    SWR_KEYS.pluginActivity(pluginId),
    errorHandlingFetcher
  );

  if (isLoading)
    return (
      <Section height="auto" className="min-h-40">
        <IconLoader />
      </Section>
    );
  if (error && !data)
    return (
      <MessageCard
        outerPadding={1}
        innerPadding={1}
        variant="error"
        title={t("loadFailed")}
      />
    );

  const columns: TableColumn<PluginActivityEvent>[] = [
    {
      kind: "data",
      field: "at",
      title: t("columns.date"),
      weight: 22,
      cell: (at) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {format.dateTime(new Date(at), {
            dateStyle: "medium",
            timeStyle: "short",
          })}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "event",
      title: t("columns.event"),
      width: { weight: 48 },
      truncate: true,
      cell: (event) => (
        <Section gap={0} alignItems="start" height="auto">
          <Text
            as="p"
            font="main-ui-action"
            color="text-04"
            maxLines={1}
            overflowTooltip
          >
            {t(`events.${event.kind}`, { number: event.version_number })}
          </Text>
          {event.reason && (
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              // The row has room for the event and one more line.
              maxLines={1}
              overflowTooltip
            >
              {event.reason}
            </Text>
          )}
        </Section>
      ),
    },
    {
      kind: "display",
      id: "by",
      title: t("columns.by"),
      width: { weight: 30 },
      truncate: true,
      cell: (event) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {event.by_email ??
            // Only a plugin manager sees who made a decision.
            (event.kind === "approved" || event.kind === "denied"
              ? t("anAdmin")
              : versionCopy("unknownAuthor"))}
        </Text>
      ),
    },
  ];
  return (
    <AdminTable
      label={t("tableLabel")}
      items={data ?? []}
      columns={columns}
      getRowId={(event) => `${event.kind}:${event.id}`}
    />
  );
}
