"use client";

import useSWR from "swr";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section, TagList } from "@opal/layouts";
import { errorHandlingFetcher } from "@/lib/fetcher";
import type { TaskIntegrationView } from "@/lib/scheduledTasks/taskTypes";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";

interface TaskActionPoliciesSummaryProps {
  /** The task's integrations. */
  url: string;
}

export default function TaskActionPoliciesSummary({
  url,
}: TaskActionPoliciesSummaryProps) {
  const t = useTranslations("actionPolicies");
  const { data, error, mutate } = useSWR<TaskIntegrationView[], Error>(
    url,
    errorHandlingFetcher
  );
  const enabledIntegrations = data?.filter(
    (integration) => integration.enabled
  );
  return (
    <Section height="auto" alignItems="stretch" gap={2}>
      <Text font="secondary-action" color="text-03">
        {t("taskAccessTitle")}
      </Text>
      {error && !data ? (
        <ActionPoliciesLoadError retry={() => void mutate()} />
      ) : !enabledIntegrations ? (
        <Text font="secondary-body" color="text-03">
          {t("loading")}
        </Text>
      ) : enabledIntegrations.length === 0 ? (
        <Text font="secondary-body" color="text-03">
          {t("noEnabledApps")}
        </Text>
      ) : (
        <TagList
          items={enabledIntegrations.map((integration) => ({
            id: String(integration.id),
            label: integration.name,
          }))}
        />
      )}
    </Section>
  );
}
