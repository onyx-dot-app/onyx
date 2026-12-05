"use client";

import { useTranslations } from "next-intl";
import { Card, CodePanel, Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import type { PluginHook, PluginHookSummary } from "@/lib/plugins/types";

interface PluginHookListProps {
  /** A hook with a `script` also shows the text of the script. */
  hooks: (PluginHookSummary | PluginHook)[];
}

/** The pre-tool hooks of a plugin that Onyx runs: the action of each hook,
 * its script, and the arguments and headers that it declares. */
export default function PluginHookList({ hooks }: PluginHookListProps) {
  const t = useTranslations("plugins.hooks");
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      {hooks.map((hook, index) => (
        // Two hooks can have one matcher and one script.
        <Card key={`${index}:${hook.matcher}:${hook.script_path}`} padding={2}>
          <Content
            font="main-ui-action"
            title={t("action", {
              tool: hook.tool_name,
              server: hook.need_name,
            })}
            description={t("script", { path: hook.script_path })}
          />
          {hook.sets_arguments.length > 0 && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("setsArguments", { names: hook.sets_arguments.join(", ") })}
            </Text>
          )}
          {hook.reads_headers.length > 0 && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("readsHeaders", { names: hook.reads_headers.join(", ") })}
            </Text>
          )}
          {"script" in hook && (
            <CodePanel>
              <CodePanel.Header title={hook.script_path} />
              <CodePanel.Lines
                lines={hook.script
                  .replace(/\n$/, "")
                  .split("\n")
                  .map((content) => ({ content }))}
              />
            </CodePanel>
          )}
        </Card>
      ))}
    </Section>
  );
}
