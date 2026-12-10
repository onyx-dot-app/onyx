"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import { Table, Text, type TableColumn } from "@opal/components";
import { Section } from "@opal/layouts";
import type { PluginHook } from "@/lib/plugins/types";

interface Row {
  id: string;
  hook: PluginHook;
}

interface PluginHookListProps {
  hooks: readonly PluginHook[];
  /** The hooks are of a version that does not run for the user yet. */
  paused?: boolean;
}

/** A plugin's hook entries: the event, the tools it matches, the command or
 * preset arguments, and whether Onyx runs it, with the reason when it does not. */
export default function PluginHookList({
  hooks,
  paused = false,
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
        cell: ({ hook }) => (
          <Section gap={0} alignItems="start" height="auto">
            <Text as="p" font="main-ui-action" color="text-04" maxLines={1}>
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
                maxLines={2}
                overflowTooltip
              >
                {hook.command ?? t("typeOnly", { type: hook.type })}
              </Text>
            )}
            {hook.unsupported_reason && (
              <Text as="p" font="secondary-body" color="status-warning-05">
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
            color={hook.supported && !paused ? "text-04" : "text-03"}
            maxLines={1}
          >
            {!hook.supported
              ? t("state.skipped")
              : paused
                ? t("state.paused")
                : t("state.runs")}
          </Text>
        ),
      },
    ],
    [t, paused]
  );

  return (
    <Table
      label={t("label")}
      appearance="list"
      pageSize={false}
      items={rows}
      columns={columns}
      getRowId={(row) => row.id}
    />
  );
}
