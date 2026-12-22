"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSwitch, Text } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { SvgShield } from "@opal/icons";
import type { IconFunctionComponent, RichNodes } from "@opal/types";
import { richNodes } from "@opal/utils";
import {
  useIntegrationViewProblem,
  useReturnPath,
} from "@/lib/scheduledTasks/hooks";
import { savedPolicy } from "@/lib/integrations/utils";
import type { MemberIntegration, PolicyValue } from "@/lib/integrations/types";
import type {
  TaskActionSettings,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import { taskActionPolicy } from "@/lib/scheduledTasks/utils";
import { taskIntegrationLogo } from "@/sections/scheduledTasks/taskIntegrationLogo";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

type IntegrationLineProps = {
  icon: IconFunctionComponent;
  name: string;
  /** Shows the whole status, on as many lines as it needs. */
  fullStatus?: boolean;
  children?: ReactNode;
} & (
  | { status: string | RichNodes; warning?: never }
  | {
      status: string;
      /** Shows the status as a warning. */
      warning: boolean;
    }
);

/** One integration in a task's lists: logo, name, status and its controls. */
export function IntegrationLine({
  icon,
  name,
  status,
  warning,
  fullStatus,
  children,
}: IntegrationLineProps) {
  return (
    <ContentAction
      icon={icon}
      title={name}
      titleMaxLines={1}
      description={
        warning
          ? richNodes(
              <Text
                as="p"
                font="secondary-body"
                color="status-warning-05"
                maxLines={fullStatus ? undefined : 2}
                overflowTooltip={!fullStatus}
              >
                {status}
              </Text>
            )
          : status
      }
      // Rich text clamps itself, so a long warning keeps its tooltip.
      descriptionMaxLines={warning || fullStatus ? undefined : 2}
      rightChildren={
        <Section flexDirection="row" width="auto" height="auto" gap={1}>
          {children}
        </Section>
      }
    />
  );
}

interface TaskIntegrationRowProps {
  integration: TaskIntegrationView;
  /** The same integration in Customize, for its logo and its sign-in. */
  member: MemberIntegration | undefined;
  enabled: boolean;
  settings: TaskActionSettings;
  onEdit: () => void;
  onToggle: (enabled: boolean) => void;
  onConnected: () => void;
  /** Called before a blocked sign-in tab moves the sign-in to this page. */
  onRedirect?: () => boolean | void;
  /** Loads the member data again after it failed to load. */
  onRetryMember?: () => void;
}

export default function TaskIntegrationRow({
  integration,
  member,
  enabled,
  settings,
  onEdit,
  onToggle,
  onConnected,
  onRedirect,
  onRetryMember,
}: TaskIntegrationRowProps) {
  const t = useTranslations("actionPolicies");
  const returnPath = useReturnPath();
  const counts: Record<PolicyValue, number> = {
    allow: 0,
    ask: 0,
    blocked: 0,
  };
  for (const action of integration.actions)
    if (action.available)
      counts[savedPolicy(taskActionPolicy(settings, action))]++;
  const signInProblem = integration.status.state !== "connected";
  const problem = useIntegrationViewProblem()(integration);

  return (
    <IntegrationLine
      icon={taskIntegrationLogo(integration, member && [member])}
      name={integration.name}
      warning={problem !== null}
      status={
        problem ??
        (!enabled
          ? t("disabledForTask")
          : member?.access.state === "not_connected"
            ? t("taskPolicyCountsOffInChats", counts)
            : t("taskPolicyCounts", counts))
      }
    >
      {signInProblem ? (
        // The task keeps its link, so it works once connected.
        member ? (
          <IntegrationConnectButton
            integration={member}
            returnPath={returnPath}
            onConnected={onConnected}
            onRedirect={onRedirect}
          />
        ) : (
          onRetryMember && (
            <Button size="sm" prominence="secondary" onClick={onRetryMember}>
              {t("retry")}
            </Button>
          )
        )
      ) : (
        <Button
          icon={SvgShield}
          size="sm"
          prominence="tertiary"
          aria-label={t("appTitle", { name: integration.name })}
          tooltip={t("title")}
          onClick={onEdit}
        />
      )}
      {/* The owner can also take an integration that cannot run off the task. */}
      <InputSwitch
        checked={enabled}
        aria-label={t("enableAppForTask", { app: integration.name })}
        onCheckedChange={onToggle}
      />
    </IntegrationLine>
  );
}
