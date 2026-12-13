"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSwitch, Text } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { SvgShield } from "@opal/icons";
import type { IconFunctionComponent, RichNodes } from "@opal/types";
import { richNodes } from "@opal/utils";
import { useReturnPath } from "@/lib/scheduledTasks/hooks";
import type {
  MemberIntegration,
  EffectivePolicy,
} from "@/lib/integrations/types";
import type {
  TaskActionSettings,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import { taskActionPolicy } from "@/lib/scheduledTasks/utils";
import { taskIntegrationLogo } from "@/sections/scheduledTasks/taskIntegrationLogo";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";

type IntegrationLineProps = {
  icon: IconFunctionComponent;
  name: string;
  /** Muted text beside the name, such as the products that are on. */
  suffix?: string;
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
  suffix,
  status,
  warning,
  children,
}: IntegrationLineProps) {
  return (
    <ContentAction
      icon={icon}
      title={name}
      titleMaxLines={1}
      suffix={suffix}
      description={
        warning
          ? richNodes(
              <Text
                as="p"
                font="secondary-body"
                color="status-warning-05"
                maxLines={2}
                overflowTooltip
              >
                {status}
              </Text>
            )
          : status
      }
      // Rich text clamps itself, so a long warning keeps its tooltip.
      descriptionMaxLines={warning ? undefined : 2}
      rightChildren={
        <Section flexDirection="row" width="auto" height="auto" gap={1}>
          {children}
        </Section>
      }
    />
  );
}

/** The products that are on of a catalog integration, which tell it apart
 * from another integration of the same catalog entry. */
export function productsSuffix(
  member: Pick<MemberIntegration, "products"> | undefined
): string | undefined {
  return (
    member?.products.map((product) => product.name).join(", ") || undefined
  );
}

interface TaskIntegrationProblemProps {
  integration: TaskIntegrationView;
}

/** Why a run cannot use the integration: the member reason of one that is
 * not connected, or that a run cannot use it. Nothing when a run can. */
export function TaskIntegrationProblem({
  integration,
}: TaskIntegrationProblemProps) {
  const t = useTranslations("actionPolicies");
  const stateCopy = useIntegrationStateCopy();
  const connected = integration.status.state === "connected";
  if (connected && integration.runnable) return null;
  if (!connected && stateCopy.memberReason(integration.access) !== null)
    return <MemberReasonText access={integration.access} />;
  return (
    <Text
      as="p"
      font="secondary-body"
      color="status-warning-05"
      maxLines={2}
      overflowTooltip
    >
      {connected
        ? t("notRunnable", { name: integration.name })
        : t("needsSignIn", { name: integration.name })}
    </Text>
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
  const counts: Record<EffectivePolicy, number> = {
    allow: 0,
    auto: 0,
    ask: 0,
    blocked: 0,
  };
  for (const action of integration.actions)
    if (action.available) counts[taskActionPolicy(settings, action)]++;
  const signInProblem = integration.status.state !== "connected";

  return (
    <IntegrationLine
      icon={taskIntegrationLogo(integration, member && [member])}
      name={integration.name}
      suffix={productsSuffix(member)}
      status={
        signInProblem || !integration.runnable
          ? richNodes(<TaskIntegrationProblem integration={integration} />)
          : !enabled
            ? t("disabledForTask")
            : member?.access.state === "not_connected"
              ? t("taskPolicyCountsOffInChats", counts)
              : t("taskPolicyCounts", counts)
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
