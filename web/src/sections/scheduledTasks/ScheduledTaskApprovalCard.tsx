"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useNavigation } from "@opal/navigation";

import { Button, Popover, Text } from "@opal/components";
import { useOverflow } from "@opal/hooks";
import { SvgArrowRight, SvgCalendar } from "@opal/icons";
import { Content, Section, TagList } from "@opal/layouts";
import { stripBidiControls } from "@opal/utils";
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import type {
  ApprovalStatus,
  ApprovalSubmitDecision,
} from "@/lib/approvals/types";
import type { ScheduledTaskApproval } from "@/lib/scheduledTasks/approval";
import { useScheduledTaskFormat } from "@/lib/scheduledTasks/hooks";
import { scheduledTaskHref } from "@/lib/scheduledTasks/paths";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import ApprovalDetailList from "@/sections/approvals/ApprovalDetailList";
import { skillIcon } from "@/sections/customize/skillIcon";

// Past this many tags, a "+N" tag shows the rest.
const MAX_VISIBLE_TAGS = 6;
// The card shows at most this many next runs.
const MAX_NEXT_RUNS = 3;
// The prompt shows this many lines until the user asks for all of it.
const PROMPT_PREVIEW_LINES = 3;

interface ScheduledTaskApprovalCardProps {
  /** The task that the agent wants to create or turn on again. */
  task: ScheduledTaskApproval;
  /** The tool that made the request, which names the card's action. */
  toolName: string;
  expiresAt?: string | null;
  status: ApprovalStatus;
  onDecide: (decision: ApprovalSubmitDecision) => Promise<void>;
}

/**
 * The approval card of a scheduled task that the agent wants to create, or of
 * a paused task that it wants to resume. It shows what the task does, when it
 * runs, and what it can use. The user approves each request one at a time.
 */
export default function ScheduledTaskApprovalCard({
  task,
  toolName,
  expiresAt,
  status,
  onDecide,
}: ScheduledTaskApprovalCardProps) {
  const t = useTranslations("scheduledTasks.approval");
  const tDetail = useTranslations("scheduledTasks.detail.overview");
  const tEditor = useTranslations("scheduledTasks.editor");
  const tPolicies = useTranslations("actionPolicies");
  const tPayload = useTranslations("common.payloadView");
  const timeFormat = useScheduledTaskFormat();
  const navigation = useNavigation();
  const action = task.kind === "scheduled_task_resume" ? "resume" : "create";
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptText, setPromptText] = useState<HTMLElement | null>(null);
  const promptCut = useOverflow(promptText);

  // The model and the user choose these strings, so they show without bidi
  // controls.
  const timeZone = stripBidiControls(task.timezone);
  const prompt = stripBidiControls(task.prompt);
  const schedule = stripBidiControls(
    timeFormat.schedule({
      // An advanced rule reads better in the server's words than as cron.
      editor_state:
        task.editor_state?.mode === "advanced" ? null : task.editor_state,
      human_readable_schedule: task.schedule,
    })
  );
  const nextRuns = task.next_runs
    .slice(0, MAX_NEXT_RUNS)
    .map((run) => timeFormat.absolute(run, task.timezone));
  const firstRun = nextRuns[0];

  const nextRunValue = (
    <Section
      flexDirection="row"
      justifyContent="start"
      gap={0.25}
      height="auto"
    >
      <Text font="secondary-body" color="text-05">
        {firstRun ?? tDetail("notScheduled")}
      </Text>
      {nextRuns.length > 1 && (
        <Popover>
          <Popover.Trigger asChild>
            <Button
              icon={SvgCalendar}
              prominence="tertiary"
              size="2xs"
              tooltip={t("nextRuns.button")}
              aria-label={t("nextRuns.button")}
            />
          </Popover.Trigger>
          <Popover.Content align="start" padding={3} gap={1}>
            <Text as="p" font="secondary-action" color="text-04">
              {t("nextRuns.title")}
            </Text>
            {nextRuns.map((run) => (
              <Text key={run} as="p" font="secondary-body" color="text-05">
                {run}
              </Text>
            ))}
            <Text as="p" font="secondary-body" color="text-03">
              {t("nextRuns.timeZone", { timeZone })}
            </Text>
          </Popover.Content>
        </Popover>
      )}
    </Section>
  );

  const promptValue = (
    <Section gap={0.25} alignItems="stretch" height="auto">
      <div className="rounded-08 border border-border-01 bg-background-tint-01 px-2 py-1.5 whitespace-pre-wrap">
        <Text
          ref={setPromptText}
          as="p"
          font="secondary-body"
          color="text-05"
          wordWrap="wrap-anywhere"
          maxLines={promptExpanded ? undefined : PROMPT_PREVIEW_LINES}
        >
          {prompt}
        </Text>
      </div>
      {(promptCut || promptExpanded) && (
        <Section alignItems="end" height="auto">
          <Button
            prominence="tertiary"
            size="sm"
            aria-expanded={promptExpanded}
            onClick={() => setPromptExpanded((expanded) => !expanded)}
          >
            {promptExpanded
              ? tPayload("showLess.button")
              : tPayload("showMore.button")}
          </Button>
        </Section>
      )}
    </Section>
  );

  const none = (
    <Text font="secondary-body" color="text-03">
      {t("none")}
    </Text>
  );

  const integrationsList =
    // A lookup that failed: a new task gets every available integration,
    // but a paused task's own list is unknown.
    task.integrations === null ? (
      task.kind === "scheduled_task_create" ? (
        <Text font="secondary-body" color="text-05">
          {t("integrations.all")}
        </Text>
      ) : (
        <Text font="secondary-body" color="text-03">
          {t("integrations.loadFailed")}
        </Text>
      )
    ) : task.integrations.length === 0 ? (
      none
    ) : (
      <TagList
        maxVisible={MAX_VISIBLE_TAGS}
        items={task.integrations.map((integration) => {
          const name = stripBidiControls(integration.name);
          const logo = getAppTypeLogo(appType(integration.app_type));
          return {
            id: String(integration.id),
            label: name,
            icon: logo,
            error: integration.needs_sign_in,
            details: (
              <>
                <Content
                  font="main-ui-action"
                  icon={logo}
                  title={name}
                  description={tPolicies("taskPolicyCounts", {
                    allow: integration.allowed,
                    ask: integration.ask,
                    blocked: integration.blocked,
                  })}
                />
                {integration.needs_sign_in && (
                  <Text as="p" font="secondary-body" color="status-warning-05">
                    {tPolicies("needsSignIn", { name })}
                  </Text>
                )}
              </>
            ),
          };
        })}
      />
    );
  // A new task's integrations change on its page after creation; a paused
  // task's page is already there.
  const integrationsFooter =
    task.kind === "scheduled_task_resume" ? (
      <Section alignItems="start" height="auto">
        <Button
          prominence="tertiary"
          size="sm"
          rightIcon={SvgArrowRight}
          {...navigation.linkTo(scheduledTaskHref(task.task_id))}
        >
          {t("openTask")}
        </Button>
      </Section>
    ) : (
      status === "pending" &&
      !!task.integrations?.length && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("integrations.note")}
        </Text>
      )
    );
  const integrationsValue = (
    <Section gap={0.25} alignItems="stretch" height="auto">
      {integrationsList}
      {integrationsFooter}
    </Section>
  );

  // A skill list that the server could not read leaves the row out.
  const skillRows =
    task.skills === null
      ? []
      : [
          {
            id: "skills",
            label: t("skills.label", { count: task.skills.length }),
            value:
              task.skills.length === 0 ? (
                none
              ) : (
                <TagList
                  maxVisible={MAX_VISIBLE_TAGS}
                  items={task.skills.map((skill) => {
                    const name = stripBidiControls(skill.name);
                    const description =
                      skill.description === null
                        ? null
                        : stripBidiControls(skill.description);
                    const icon = skillIcon({
                      ...skill,
                      description: skill.description ?? "",
                    });
                    return {
                      id: skill.id,
                      label: name,
                      icon,
                      details:
                        description === null ? undefined : (
                          <Content
                            font="main-ui-action"
                            icon={icon}
                            title={name}
                            description={description}
                          />
                        ),
                    };
                  })}
                />
              ),
          },
        ];

  return (
    <ApprovalCard
      actions={[
        {
          id: toolName,
          name: t(`headline.${action}`, { name: stripBidiControls(task.name) }),
        },
      ]}
      subtitle={t("scheduleLine", { schedule, timeZone })}
      approveLabel={{
        button: t(`approve.${action}.button`),
        ariaLabel: t(`approve.${action}.ariaLabel`),
      }}
      canApproveForSession={false}
      expiresAt={expiresAt}
      status={status}
      onDecide={onDecide}
      body={
        <Section gap={0.75} alignItems="stretch" height="auto">
          <ApprovalDetailList
            rows={[
              { id: "nextRun", label: t("nextRun"), value: nextRunValue },
              { id: "prompt", label: tDetail("prompt"), value: promptValue },
              {
                id: "integrations",
                label:
                  task.integrations === null
                    ? tPolicies("taskAppsTitle")
                    : t("integrations.label", {
                        count: task.integrations.length,
                      }),
                value: integrationsValue,
              },
              ...skillRows,
            ]}
          />
          <Text as="p" font="secondary-body" color="text-03">
            {tEditor("description")}
          </Text>
        </Section>
      }
    />
  );
}
