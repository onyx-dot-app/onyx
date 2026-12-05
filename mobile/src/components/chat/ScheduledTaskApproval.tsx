// The approval body for an agent's request to create a scheduled task or to resume a paused one.
// The server sends a typed payload with kind "scheduled_task_create" or "scheduled_task_resume"; any
// other payload shows the generic ApprovalPayload. A resume payload describes the task as it will
// run after the update.
import {
  SCHEDULE_TOOLS,
  type ScheduleToolKind,
  stripBidiControls,
} from "@onyx-ai/shared/utils";
import { type ReactNode, useState } from "react";
import { Pressable, ScrollView, View } from "react-native";

import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Sheet } from "@/components/ui/sheet";
import { Text } from "@/components/ui/text";
import SvgAlertCircle from "@/icons/alert-circle";
import SvgBookOpen from "@/icons/book-open";
import SvgPlug from "@/icons/plug";
import type { IconFunctionComponent } from "@/icons/types";
import SvgGithub from "@/logos/github";
import SvgGmail from "@/logos/gmail";
import SvgGoogleCalendar from "@/logos/google-calendar";
import SvgGoogleDrive from "@/logos/google-drive";
import SvgHubspot from "@/logos/hubspot";
import SvgLinear from "@/logos/linear";
import SvgNotion from "@/logos/notion";
import SvgSlack from "@/logos/slack";
import SvgZendesk from "@/logos/zendesk";

// The meta line stacks at most this many integration logos.
const MAX_STACKED_LOGOS = 3;
// The prompt preview shows this many lines. A longer prompt offers Show more.
const PROMPT_PREVIEW_LINES = 2;
// The sheet lists scroll past this height.
const SHEET_LIST_MAX_HEIGHT = 400;

// The built-in values of the backend's ExternalAppType. CUSTOM, a type this app does not know,
// and an integration with no app show the plug.
const APP_TYPE_LOGOS: Partial<Record<string, IconFunctionComponent>> = {
  SLACK: SvgSlack,
  GOOGLE_CALENDAR: SvgGoogleCalendar,
  GOOGLE_DRIVE: SvgGoogleDrive,
  GMAIL: SvgGmail,
  LINEAR: SvgLinear,
  GITHUB: SvgGithub,
  HUBSPOT: SvgHubspot,
  NOTION: SvgNotion,
  ZENDESK: SvgZendesk,
};

interface ApprovalIntegration {
  id: number;
  name: string;
  // An uppercase app type, such as "GOOGLE_DRIVE"; null for an integration with no app.
  app_type: string | null;
  needs_sign_in: boolean;
}

interface ApprovalSkill {
  // A built-in skill's row id or a custom skill's plugin id; two skills can share a name.
  id: string;
  source: "builtin" | "custom";
  name: string;
  description: string | null;
}

interface ScheduledTaskFields {
  name: string;
  prompt: string;
  // The server's description of the schedule in the task timezone.
  schedule: string;
  timezone: string;
  // Up to 3 ISO 8601 UTC instants.
  next_runs: string[];
  // null when the server could not look them up.
  integrations: ApprovalIntegration[] | null;
  skills: ApprovalSkill[] | null;
}

export type ScheduledTaskApproval = ScheduledTaskFields &
  (
    | { kind: "scheduled_task_create" }
    // The paused task that the agent turns on again.
    | { kind: "scheduled_task_resume"; task_id: string }
  );

export const SCHEDULED_TASK_WORDING = {
  scheduled_task_create: {
    header: "Create scheduled task",
    approve: "Create",
    approveLabel: "Create this scheduled task",
  },
  scheduled_task_resume: {
    header: "Resume scheduled task",
    approve: "Resume",
    approveLabel: "Resume this scheduled task",
  },
} as const satisfies Record<
  ScheduledTaskApproval["kind"],
  { header: string; approve: string; approveLabel: string }
>;

function isListOf(
  value: unknown,
  isItem: (item: Record<string, unknown>) => boolean,
): boolean {
  return (
    value === null ||
    (Array.isArray(value) &&
      value.every(
        (item) =>
          typeof item === "object" &&
          item !== null &&
          isItem(item as Record<string, unknown>),
      ))
  );
}

// The payload kind that each built-in task tool asks approval for. The variant needs the server's
// tool name as well as the payload kind, so that another tool (an MCP tool, say) whose arguments
// look like a task payload keeps the generic card.
const APPROVAL_KINDS: Partial<
  Record<ScheduleToolKind, ScheduledTaskApproval["kind"]>
> = {
  create: "scheduled_task_create",
  update: "scheduled_task_resume",
};

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function scheduledTaskApproval(
  toolName: string,
  args: Record<string, unknown>,
): ScheduledTaskApproval | null {
  const toolKind = SCHEDULE_TOOLS.get(toolName);
  const kind = toolKind === undefined ? undefined : APPROVAL_KINDS[toolKind];
  // As web's guard does, the payload must name a time zone that the device's ICU knows and
  // give its next runs as instants.
  let knownZone = typeof args.timezone === "string";
  try {
    if (knownZone)
      Intl.DateTimeFormat(undefined, { timeZone: args.timezone as string });
  } catch {
    knownZone = false;
  }
  if (
    kind === undefined ||
    args.kind !== kind ||
    (args.kind === "scheduled_task_resume" &&
      (typeof args.task_id !== "string" || !UUID_PATTERN.test(args.task_id))) ||
    typeof args.name !== "string" ||
    typeof args.prompt !== "string" ||
    typeof args.schedule !== "string" ||
    !knownZone ||
    !Array.isArray(args.next_runs) ||
    !args.next_runs.every(
      (run) => typeof run === "string" && !Number.isNaN(Date.parse(run)),
    ) ||
    !isListOf(
      args.integrations,
      (item) =>
        typeof item.id === "number" &&
        typeof item.name === "string" &&
        (item.app_type === null || typeof item.app_type === "string") &&
        typeof item.needs_sign_in === "boolean",
    ) ||
    !isListOf(
      args.skills,
      (item) =>
        typeof item.id === "string" &&
        (item.source === "builtin" || item.source === "custom") &&
        typeof item.name === "string" &&
        (item.description === null || typeof item.description === "string"),
    )
  ) {
    return null;
  }
  // The model and the user write these strings, so they show without bidi controls.
  const task = args as unknown as ScheduledTaskApproval;
  return {
    ...task,
    name: stripBidiControls(task.name),
    prompt: stripBidiControls(task.prompt),
    schedule: stripBidiControls(task.schedule),
    timezone: stripBidiControls(task.timezone),
    integrations:
      task.integrations?.map((integration) => ({
        ...integration,
        name: stripBidiControls(integration.name),
      })) ?? null,
    skills:
      task.skills?.map((skill) => ({
        ...skill,
        name: stripBidiControls(skill.name),
        description:
          skill.description === null
            ? null
            : stripBidiControls(skill.description),
      })) ?? null,
  };
}

function plural(count: number, one: string, other: string): string {
  return `${count} ${count === 1 ? one : other}`;
}

function SheetRow({
  icon,
  title,
  lines,
}: {
  icon: IconFunctionComponent;
  title: string;
  lines: { text: string; warning?: boolean }[];
}) {
  return (
    <View className="flex-row gap-8 py-8">
      <View className="pt-2">
        <Icon as={icon} size={16} className="text-text-03" />
      </View>
      <View className="flex-1 gap-2">
        <Text font="main-ui-action" color="text-05">
          {title}
        </Text>
        {lines.map((line) => (
          <Text
            key={line.text}
            font="secondary-body"
            color={line.warning ? "status-warning-05" : "text-03"}
          >
            {line.text}
          </Text>
        ))}
      </View>
    </View>
  );
}

// One part of the meta line: a quiet button that opens its list in a bottom sheet.
function MetaPart({
  label,
  accessibilityLabel,
  leading,
  warning = false,
  sheetTitle,
  children,
}: {
  label: string;
  accessibilityLabel: string;
  leading: ReactNode;
  warning?: boolean;
  sheetTitle: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Pressable
        accessibilityRole="button"
        accessibilityLabel={accessibilityLabel}
        accessibilityHint={`Shows the ${sheetTitle.toLowerCase()}`}
        // A real 44pt box, since RN clips a hit slop to the parent's bounds.
        style={{ minHeight: 44 }}
        onPress={() => setOpen(true)}
        className="flex-row items-center gap-4 rounded-04 active:bg-background-tint-02"
      >
        {leading}
        <Text font="secondary-body" color="text-03">
          {label}
        </Text>
        {warning ? (
          <Icon
            as={SvgAlertCircle}
            size={12}
            className="text-status-warning-05"
          />
        ) : null}
      </Pressable>
      <Sheet visible={open} onClose={() => setOpen(false)} title={sheetTitle}>
        <ScrollView style={{ maxHeight: SHEET_LIST_MAX_HEIGHT }}>
          {children}
        </ScrollView>
      </Sheet>
    </>
  );
}

function IntegrationsPart({ task }: { task: ScheduledTaskApproval }) {
  const integrations = task.integrations;
  if (integrations === null) {
    return (
      <Text font="secondary-body" color="text-03">
        Could not load the integrations
      </Text>
    );
  }
  if (integrations.length === 0) return null;
  const logoOf = (appType: string | null) =>
    (appType === null ? undefined : APP_TYPE_LOGOS[appType]) ?? SvgPlug;
  const logos = [
    ...new Set(integrations.map((integration) => logoOf(integration.app_type))),
  ].slice(0, MAX_STACKED_LOGOS);
  const signIn = integrations.filter(
    (integration) => integration.needs_sign_in,
  );
  const label = plural(integrations.length, "integration", "integrations");
  return (
    <MetaPart
      label={label}
      accessibilityLabel={
        signIn.length > 0 ? `${label}, ${signIn.length} need sign-in` : label
      }
      warning={signIn.length > 0}
      sheetTitle="Integrations"
      leading={
        <View className="flex-row">
          {logos.map((logo, index) => (
            <View
              key={index}
              className={
                index === 0
                  ? "h-20 w-20 items-center justify-center rounded-full border border-border-01 bg-background-neutral-00"
                  : "-ml-6 h-20 w-20 items-center justify-center rounded-full border border-border-01 bg-background-neutral-00"
              }
            >
              <Icon as={logo} size={12} />
            </View>
          ))}
        </View>
      }
    >
      {integrations.map((integration) => (
        <SheetRow
          key={integration.id}
          icon={logoOf(integration.app_type)}
          title={integration.name}
          lines={
            integration.needs_sign_in
              ? [{ text: `${integration.name} needs sign-in.`, warning: true }]
              : []
          }
        />
      ))}
    </MetaPart>
  );
}

function SkillsPart({ skills }: { skills: ApprovalSkill[] | null }) {
  if (skills === null) {
    return (
      <Text font="secondary-body" color="text-03">
        Could not load the skills
      </Text>
    );
  }
  if (skills.length === 0) return null;
  const label = plural(skills.length, "skill", "skills");
  return (
    <MetaPart
      label={label}
      accessibilityLabel={label}
      sheetTitle="Skills"
      leading={<Icon as={SvgBookOpen} size={14} className="text-text-03" />}
    >
      {skills.map((skill) => (
        <SheetRow
          key={skill.id}
          icon={SvgBookOpen}
          title={skill.name}
          lines={
            skill.description === null ? [] : [{ text: skill.description }]
          }
        />
      ))}
    </MetaPart>
  );
}

// The task's prompt as a short preview that expands in place.
export function ScheduledTaskPrompt({ prompt }: { prompt: string }) {
  const [promptExpanded, setPromptExpanded] = useState(false);
  // The heights of the two-line preview and of the full prompt at the card's width. Layout events
  // work on every platform, so the preview knows when it cuts the prompt.
  const [previewHeight, setPreviewHeight] = useState(0);
  const [fullHeight, setFullHeight] = useState(0);
  return (
    <View className="items-start gap-2 rounded-08 bg-background-tint-01 px-8 py-6">
      <View className="self-stretch">
        <Text
          testID="scheduled-task-prompt-preview"
          font="secondary-body"
          color="text-05"
          maxLines={promptExpanded ? undefined : PROMPT_PREVIEW_LINES}
          onLayout={
            promptExpanded
              ? undefined
              : (event) => setPreviewHeight(event.nativeEvent.layout.height)
          }
        >
          {prompt}
        </Text>
        {/* An invisible copy with no line limit measures the full prompt. */}
        <Text
          testID="scheduled-task-prompt-measure"
          font="secondary-body"
          accessibilityElementsHidden
          importantForAccessibility="no-hide-descendants"
          onLayout={(event) => setFullHeight(event.nativeEvent.layout.height)}
          style={{
            position: "absolute",
            top: 0,
            left: 0,
            right: 0,
            opacity: 0,
          }}
        >
          {prompt}
        </Text>
      </View>
      {promptExpanded || fullHeight > previewHeight + 1 ? (
        <Button
          prominence="tertiary"
          size="sm"
          onPress={() => setPromptExpanded((expanded) => !expanded)}
          className="self-end"
        >
          {promptExpanded ? "Show less" : "Show more"}
        </Button>
      ) : null}
    </View>
  );
}

// One quiet line with the integrations and the skills, then any `children` (such as a link).
// Each part opens its list in a bottom sheet.
export function ScheduledTaskMeta({
  task,
  children,
}: {
  task: ScheduledTaskApproval;
  children?: ReactNode;
}) {
  const hasIntegrations =
    task.integrations === null || task.integrations.length > 0;
  const hasSkills = task.skills === null || task.skills.length > 0;
  if (!hasIntegrations && !hasSkills && !children) return null;
  const separator = (
    <Text font="secondary-body" color="text-03">
      ·
    </Text>
  );
  return (
    <View className="flex-row flex-wrap items-center gap-x-6">
      {hasIntegrations ? <IntegrationsPart task={task} /> : null}
      {hasIntegrations && hasSkills ? separator : null}
      {hasSkills ? <SkillsPart skills={task.skills} /> : null}
      {children}
    </View>
  );
}
