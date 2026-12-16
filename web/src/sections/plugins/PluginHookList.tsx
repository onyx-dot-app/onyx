"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Text, type TableColumn } from "@opal/components";
import { Section } from "@opal/layouts";
import type { PluginHook } from "@/lib/plugins/types";
import AdminTable from "@/sections/customize/AdminTable";

interface Row {
  id: string;
  hook: PluginHook;
}

interface PluginHookListProps {
  hooks: readonly PluginHook[];
  /** Inside a preview: the footer shows only when the rows need a second
   * page. */
  embedded?: boolean;
}

/** A plugin's hook entries: the event, the tools it matches, the command or
 * preset arguments, and whether Onyx runs it, with the reason when it does not. */
export default function PluginHookList({
  hooks,
  embedded = false,
}: PluginHookListProps) {
  const t = useTranslations("plugins.hooks");
  const rows = useMemo(
    (): Row[] => hooks.map((hook, index) => ({ id: String(index), hook })),
    [hooks]
  );
  const columns = useMemo(
    (): TableColumn<Row>[] => [
      {
        kind: "display",
        id: "event",
        title: t("columns.event"),
        width: { weight: 24 },
        truncate: true,
        cell: ({ hook }) => (
          <Section gap={0} alignItems="start" height="auto">
            <Text
              as="p"
              font="main-ui-action"
              color="text-04"
              maxLines={1}
              overflowTooltip
            >
              {hook.event}
            </Text>
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {hook.matcher ?? t("allTools")}
            </Text>
          </Section>
        ),
      },
      {
        kind: "display",
        id: "command",
        title: t("columns.command"),
        width: { weight: 56 },
        truncate: true,
        cell: ({ hook }) => (
          <Section gap={0} alignItems="start" height="auto">
            {hook.arguments ? (
              Object.entries(hook.arguments).map(([name, value]) => (
                <Text
                  key={name}
                  as="p"
                  font="secondary-mono"
                  color="text-04"
                  maxLines={1}
                  overflowTooltip
                >
                  {t("presetArgument", { name, value })}
                </Text>
              ))
            ) : (
              <Text
                as="p"
                font="secondary-mono"
                color="text-04"
                maxLines={1}
                overflowTooltip
              >
                {hook.command ?? t("typeOnly", { type: hook.type })}
              </Text>
            )}
            {hook.unsupported_reason && (
              <Text
                as="p"
                font="secondary-body"
                color="status-warning-05"
                maxLines={1}
                overflowTooltip
              >
                {hook.unsupported_reason}
              </Text>
            )}
          </Section>
        ),
      },
      {
        kind: "display",
        id: "status",
        title: t("columns.status"),
        width: { weight: 20 },
        cell: ({ hook }) => (
          <Text
            as="p"
            font="main-ui-body"
            color={hook.supported ? "text-04" : "text-03"}
            maxLines={1}
            overflowTooltip
          >
            {hook.supported ? t("state.runs") : t("state.skipped")}
          </Text>
        ),
      },
    ],
    [t]
  );

  return (
    <AdminTable
      label={t("label")}
      items={rows}
      columns={columns}
      getRowId={(row) => row.id}
      {...(embedded && { footer: false })}
    />
  );
}
