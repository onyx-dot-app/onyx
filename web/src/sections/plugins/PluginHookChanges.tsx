"use client";

import { useEffect } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { CodePanel, MessageCard, Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import type { StatusColor } from "@opal/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import type {
  PluginHookChange,
  PluginHookChangeKind,
} from "@/lib/plugins/types";
import { SWR_KEYS } from "@/lib/swr-keys";

const KIND_COLOR = {
  added: "success",
  changed: "warning",
  unchanged: "default",
  removed: "error",
} as const satisfies Record<PluginHookChangeKind, StatusColor>;

interface DeclaredNamesProps {
  label: string;
  /** The names of the published hook, when the hook changed. */
  before: string[] | null;
}

/** A line of names that a hook declares. When the published hook declared
 * other names, a second line shows them. */
function DeclaredNames({ label, before }: DeclaredNamesProps) {
  const t = useTranslations("skills.reviewRequests.hooks");
  return (
    <>
      <Text as="p" font="secondary-body" color="text-03">
        {label}
      </Text>
      {before !== null && (
        <Text as="p" font="secondary-body" color="status-warning-05">
          {t("before", { value: before.join(", ") || t("none") })}
        </Text>
      )}
    </>
  );
}

function sameNames(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((name, index) => name === b[index]);
}

interface PluginHookChangesProps {
  pluginId: string;
  versionId: string;
  /** Called with whether the hooks are loaded, so the reviewer cannot approve
   * hook code that the dialog does not show. */
  onLoaded?: (loaded: boolean) => void;
}

/** For the admin who reviews a plugin version: each hook of the version with
 * the diff of its script from the published version, and each hook that the
 * version removes. Shows nothing for a version that has and removes no hook. */
export default function PluginHookChanges({
  pluginId,
  versionId,
  onLoaded,
}: PluginHookChangesProps) {
  const t = useTranslations("skills.reviewRequests.hooks");
  const hookCopy = useTranslations("plugins.hooks");
  const { data: changes, error } = useSWR<PluginHookChange[], Error>(
    SWR_KEYS.pluginVersionHookChanges(pluginId, versionId),
    errorHandlingFetcher
  );
  const loaded = changes !== undefined && !error;
  // An effect, not SWR's onSuccess: a cached read calls no onSuccess.
  useEffect(() => onLoaded?.(loaded), [loaded, onLoaded]);

  if (error)
    return (
      <MessageCard
        variant="error"
        outerPadding={1}
        innerPadding={1}
        title={t("loadFailed")}
      />
    );
  if (!changes)
    return (
      <Section height="auto">
        <IconLoader />
      </Section>
    );
  if (changes.length === 0) return null;

  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Text as="p" font="main-ui-action" color="text-04">
        {t("title")}
      </Text>
      <Text as="p" font="secondary-body" color="text-03">
        {t("note")}
      </Text>
      {changes.map(
        (
          {
            kind,
            hook,
            previous,
            server_url,
            previous_server_url,
            script_diff,
          },
          index
        ) => (
          <Section
            key={`${index}:${hook.matcher}:${hook.script_path}`}
            gap={1}
            alignItems="stretch"
            height="auto"
          >
            <Content
              font="main-ui-action"
              title={hookCopy("action", {
                tool: hook.tool_name,
                server: hook.need_name,
              })}
              badge={{ title: t(`kind.${kind}`), color: KIND_COLOR[kind] }}
            />
            <DeclaredNames
              label={t("server", { url: server_url ?? t("none") })}
              before={
                previous_server_url !== null ? [previous_server_url] : null
              }
            />
            <DeclaredNames
              label={hookCopy("setsArguments", {
                names: hook.sets_arguments.join(", ") || t("none"),
              })}
              before={
                previous &&
                !sameNames(previous.sets_arguments, hook.sets_arguments)
                  ? previous.sets_arguments
                  : null
              }
            />
            <DeclaredNames
              label={hookCopy("readsHeaders", {
                names: hook.reads_headers.join(", ") || t("none"),
              })}
              before={
                previous &&
                !sameNames(previous.reads_headers, hook.reads_headers)
                  ? previous.reads_headers
                  : null
              }
            />
            <CodePanel>
              <CodePanel.Header title={hook.script_path} />
              <CodePanel.Lines
                lines={script_diff.map((line) => ({
                  content: line.content,
                  kind: line.kind,
                }))}
                markers={kind !== "unchanged"}
              />
            </CodePanel>
          </Section>
        )
      )}
    </Section>
  );
}
