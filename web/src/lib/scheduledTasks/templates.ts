import {
  SvgBookOpen,
  SvgEye,
  SvgGlobe,
  SvgMessageCircle,
  SvgSun,
  SvgUsers,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import type { DailyWeeklyPayload } from "@/lib/scheduledTasks/taskTypes";

export const SCHEDULED_TASK_TEMPLATE_IDS = [
  "industryNews",
  "competitorWatch",
  "morningBriefing",
  "teamUpdate",
  "researchDigest",
  "customerFeedback",
] as const;

export type ScheduledTaskTemplateId =
  (typeof SCHEDULED_TASK_TEMPLATE_IDS)[number];

interface ScheduledTaskTemplate {
  icon: IconFunctionComponent;
  /** Local time; 0 = Sunday. */
  schedule: DailyWeeklyPayload;
}

const MONDAY = 1;
const FRIDAY = 5;
const WEEKDAYS = [1, 2, 3, 4, 5];

/** The suggestions on the scheduled tasks page. The name, description and
 * prompt of each are in `scheduledTasks.templates.<id>`. */
export const SCHEDULED_TASK_TEMPLATES = {
  industryNews: {
    icon: SvgGlobe,
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  competitorWatch: {
    icon: SvgEye,
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  morningBriefing: {
    icon: SvgSun,
    schedule: { time_of_day: "08:00", weekdays: WEEKDAYS },
  },
  teamUpdate: {
    icon: SvgUsers,
    schedule: { time_of_day: "16:00", weekdays: [FRIDAY] },
  },
  researchDigest: {
    icon: SvgBookOpen,
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  customerFeedback: {
    icon: SvgMessageCircle,
    schedule: { time_of_day: "09:00", weekdays: [FRIDAY] },
  },
} satisfies Record<ScheduledTaskTemplateId, ScheduledTaskTemplate>;

export function isScheduledTaskTemplateId(
  value: string | null
): value is ScheduledTaskTemplateId {
  return SCHEDULED_TASK_TEMPLATE_IDS.some((id) => id === value);
}

// A bracketed phrase with a letter, not a Markdown link (inline, reference
// or reference definition) or a check box.
const PLACEHOLDER = /(?<!\])\[([^[\]\n]{2,60})\](?![([])/g;
const REFERENCE_DEFINITION = /(?:^|\n)[ \t]{0,3}$/;
const REFERENCE_DESTINATION = /^:[ \t]*\S/;
const LETTER = /\p{L}/u;

/** The bracketed placeholders, such as `[your industry]`, that the prompt
 * of a suggestion holds until the user writes their own words. */
export function promptPlaceholders(prompt: string): string[] {
  const found = new Set<string>();
  for (const match of prompt.matchAll(PLACEHOLDER)) {
    const end = match.index + match[0].length;
    const definition =
      REFERENCE_DESTINATION.test(prompt.slice(end)) &&
      REFERENCE_DEFINITION.test(prompt.slice(0, match.index));
    if (!definition && LETTER.test(match[1] ?? "")) found.add(match[0]);
  }
  return [...found];
}
