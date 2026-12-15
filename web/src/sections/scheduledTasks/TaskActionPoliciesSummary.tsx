"use client";

import useSWR from "swr";
import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { TaskIntegrationView } from "@/lib/scheduledTasks/taskTypes";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";
import { taskIntegrationLogo } from "@/sections/scheduledTasks/taskIntegrationLogo";
import { useIntegrationViewProblem } from "@/lib/scheduledTasks/hooks";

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
  const members = useMemberIntegrations().data;
  const problemOf = useIntegrationViewProblem();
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
        enabledIntegrations.map((integration) => {
          const problem = problemOf(integration);
          return (
            <Section
              key={integration.id}
              height="auto"
              alignItems="stretch"
              gap={0.25}
            >
              <Content
                font="secondary-action"
                icon={taskIntegrationLogo(integration, members)}
                title={integration.name}
              />
              {problem && (
                <Text as="p" font="secondary-body" color="status-warning-05">
                  {problem}
                </Text>
              )}
            </Section>
          );
        })
      )}
    </Section>
  );
}
