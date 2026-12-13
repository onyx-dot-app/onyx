"use client";

import { useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { useNavigation } from "@opal/navigation";

import { Button, Popover, Text } from "@opal/components";
import { useOverflow } from "@opal/hooks";
import { SvgAlertTriangle, SvgArrowRight } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { ApprovalSubmitDecision } from "@/lib/approvals/types";
import type { ScheduledTaskApproval } from "@/lib/scheduledTasks/approval";
import { scheduledTaskHref } from "@/lib/scheduledTasks/paths";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import { skillIcon } from "@/sections/customize/skillIcon";
import { taskIntegrationLogo } from "@/sections/scheduledTasks/taskIntegrationLogo";

// The prompt shows this many lines until the user asks for all of it.
const PROMPT_PREVIEW_LINES = 2;
const STACK_ICONS = 3;
// Each icon of a stack sits on a round chip of this many pixels, and the next
// chip starts this many pixels later, so the chips overlap.
const STACK_CHIP = 16;
const STACK_STEP = 10;

/** Up to three icons on overlapping round chips, as one icon. */
function stackedIcon(icons: IconFunctionComponent[]): IconFunctionComponent {
  const shown = icons.slice(0, STACK_ICONS);
  const width = STACK_CHIP + STACK_STEP * Math.max(shown.length - 1, 0);
  return function StackedIcon({ className }: IconProps) {
    return (
      <svg
        aria-hidden
        width={width}
        height={STACK_CHIP}
        viewBox={`0 0 ${width} ${STACK_CHIP}`}
        className={className}
      >
        {/* The first icon draws last, so it sits on top. */}
        {shown
          .map((Icon, index) => (
            <g key={index}>
              <circle
                cx={STACK_CHIP / 2 + index * STACK_STEP}
                cy={STACK_CHIP / 2}
                r={STACK_CHIP / 2 - 0.5}
                strokeWidth={1}
                className="fill-background-neutral-00 stroke-border-02!"
              />
              <Icon
                x={index * STACK_STEP + 3}
                y={3}
                width={STACK_CHIP - 6}
                height={STACK_CHIP - 6}
              />
            </g>
          ))
          .reverse()}
      </svg>
    );
  };
}

function SignInWarningIcon({ className, ...props }: IconProps) {
  return (
    <SvgAlertTriangle
      {...props}
      className={cn(className, "stroke-status-warning-05!")}
    />
  );
}

interface ScheduledTaskApprovalCardProps {
  /** The task that the agent wants to create or turn on again. */
  task: ScheduledTaskApproval;
  /** The tool that made the request, which names the card's action. */
  toolName: string;
  /** A plugin hook's reason for asking. */
  reason?: string | null;
  /** Who asks: a background subagent's name. Defaults to Onyx. */
  requester?: string;
  expiresAt?: string | null;
  onDecide: (decision: ApprovalSubmitDecision) => Promise<void>;
}

/**
 * The approval card of a scheduled task that the agent wants to create, or of
 * a paused task that it wants to resume: the schedule, the prompt, and one
 * line with the integrations and skills of the task, which open in popovers.
 * The user approves each request one at a time.
 */
export default function ScheduledTaskApprovalCard({
  task,
  toolName,
  reason,
  requester,
  expiresAt,
  onDecide,
}: ScheduledTaskApprovalCardProps) {
  const t = useTranslations("scheduledTasks.approval");
  const tCard = useTranslations("common.approvalCard");
  const tPolicies = useTranslations("actionPolicies");
  const tProblems = useTranslations("scheduledTasks.integrationProblems");
  const tPayload = useTranslations("common.payloadView");
  const navigation = useNavigation();
  const action = task.kind === "scheduled_task_resume" ? "resume" : "create";
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptText, setPromptText] = useState<HTMLElement | null>(null);
  const promptCut = useOverflow(promptText);

  // The model and the user choose these strings, so they show without bidi
  // controls.
  const timeZone = stripBidiControls(task.timezone);
  const schedule = stripBidiControls(task.schedule);
  const members = useMemberIntegrations().data;
  const integrations = useMemo(
    () =>
      task.integrations?.map((integration) => ({
        ...integration,
        name: stripBidiControls(integration.name),
        logo: taskIntegrationLogo(integration, members),
      })) ?? null,
    [task.integrations, members]
  );
  const skills = useMemo(
    () =>
      task.skills?.map((skill) => ({
        ...skill,
        name: stripBidiControls(skill.name),
        description:
          skill.description === null
            ? null
            : stripBidiControls(skill.description),
        icon: skillIcon({ ...skill, description: skill.description ?? "" }),
      })) ?? null,
    [task.skills]
  );
  // The icon components keep their identity while the lists stay the same.
  const integrationStack = useMemo(
    () =>
      stackedIcon(integrations?.map((integration) => integration.logo) ?? []),
    [integrations]
  );
  const skillStack = useMemo(
    () => stackedIcon(skills?.map((skill) => skill.icon) ?? []),
    [skills]
  );

  const prompt = (
    <Section gap={0.25} alignItems="start" height="auto">
      <div className="w-full whitespace-pre-wrap border-s-2 border-border-02 ps-2.5">
        <Text
          ref={setPromptText}
          as="p"
          font="secondary-body"
          color="text-04"
          wordWrap="wrap-anywhere"
          maxLines={promptExpanded ? undefined : PROMPT_PREVIEW_LINES}
        >
          {stripBidiControls(task.prompt)}
        </Text>
      </div>
      {(promptCut || promptExpanded) && (
        <Button
          prominence="tertiary"
          size="xs"
          aria-expanded={promptExpanded}
          onClick={() => setPromptExpanded((expanded) => !expanded)}
        >
          {promptExpanded
            ? tPayload("showLess.button")
            : tPayload("showMore.button")}
        </Button>
      )}
    </Section>
  );

  const signInCount =
    integrations?.filter((integration) => integration.needs_sign_in).length ??
    0;
  const needsSignIn = signInCount > 0;
  // A null list is a lookup that failed; an empty list leaves the part out.
  const integrationsPart =
    integrations === null ? (
      <Text font="secondary-body" color="text-03">
        {t("integrations.loadFailed")}
      </Text>
    ) : integrations.length === 0 ? null : (
      <Popover>
        <Popover.Trigger asChild>
          <Button
            prominence="tertiary"
            size="sm"
            icon={integrationStack}
            rightIcon={needsSignIn ? SignInWarningIcon : undefined}
            aria-label={
              needsSignIn
                ? t("integrations.countNeedsSignIn", {
                    count: integrations.length,
                  })
                : undefined
            }
          >
            {t("integrations.count", { count: integrations.length })}
          </Button>
        </Popover.Trigger>
        <Popover.Content
          align="start"
          width={60}
          padding={1}
          aria-label={t("integrations.count", { count: integrations.length })}
        >
          <div className="max-h-72 overflow-y-auto">
            {signInCount > 1 && (
              // Names can be the same, so more than one is one sentence.
              <div className="px-2 py-1.5">
                <Text as="p" font="secondary-body" color="status-warning-05">
                  {tProblems("needsSignInCount", { count: signInCount })}
                </Text>
              </div>
            )}
            {integrations.map((integration) => (
              <div key={integration.id} className="px-2 py-1.5">
                <Content
                  font="secondary-action"
                  icon={integration.logo}
                  title={integration.name}
                />
                {integration.needs_sign_in && signInCount === 1 && (
                  <Text as="p" font="secondary-body" color="status-warning-05">
                    {tPolicies("needsSignIn", { name: integration.name })}
                  </Text>
                )}
              </div>
            ))}
          </div>
        </Popover.Content>
      </Popover>
    );

  // A null list is a lookup that failed; an empty list leaves the part out.
  const skillsPart =
    skills === null ? (
      <Text font="secondary-body" color="text-03">
        {t("skills.loadFailed")}
      </Text>
    ) : skills.length === 0 ? null : (
      <Popover>
        <Popover.Trigger asChild>
          <Button prominence="tertiary" size="sm" icon={skillStack}>
            {t("skills.count", { count: skills.length })}
          </Button>
        </Popover.Trigger>
        <Popover.Content
          align="start"
          width={60}
          padding={1}
          aria-label={t("skills.count", { count: skills.length })}
        >
          <div className="max-h-72 overflow-y-auto">
            {skills.map((skill) => (
              <div key={skill.id} className="px-2 py-1.5">
                <Content
                  font="secondary-action"
                  icon={skill.icon}
                  title={skill.name}
                  description={skill.description ?? undefined}
                />
              </div>
            ))}
          </div>
        </Popover.Content>
      </Popover>
    );

  const openTask = task.kind === "scheduled_task_resume" && (
    <Button
      prominence="tertiary"
      size="sm"
      rightIcon={SvgArrowRight}
      {...navigation.linkTo(scheduledTaskHref(task.task_id))}
    >
      {t("openTask")}
    </Button>
  );
  const metaParts = (integrationsPart || skillsPart || openTask) && (
    <>
      {integrationsPart}
      {skillsPart}
      {openTask}
    </>
  );

  return (
    <ApprovalCard
      actions={[{ id: toolName, name: t(`headline.${action}`) }]}
      subtitle={
        task.kind === "scheduled_task_resume"
          ? t("resumeLine", {
              name: stripBidiControls(task.name),
              schedule,
              timeZone,
            })
          : t("scheduleLine", { schedule, timeZone })
      }
      approveLabel={{
        button: t(`approve.${action}.button`),
        ariaLabel: t(`approve.${action}.ariaLabel`),
      }}
      collapsible={false}
      footerSummary={
        metaParts && (
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0.5}
            wrap
            width="fit"
            height="auto"
          >
            {metaParts}
          </Section>
        )
      }
      canApproveForSession={false}
      title={t(`title.${action}`, {
        requester:
          requester === undefined
            ? tCard("defaultRequester")
            : stripBidiControls(requester),
      })}
      expiresAt={expiresAt}
      onDecide={onDecide}
      body={
        <Section gap={0.5} alignItems="stretch" height="auto">
          {reason && (
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {stripBidiControls(reason)}
            </Text>
          )}
          <div className="py-1">{prompt}</div>
          {action === "create" &&
            integrations !== null &&
            integrations.length > 0 && (
              <Text as="p" font="secondary-body" color="text-03">
                {t("integrations.removeHint", { count: integrations.length })}
              </Text>
            )}
        </Section>
      }
    />
  );
}
