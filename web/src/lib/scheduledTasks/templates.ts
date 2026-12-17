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
export const WEEKDAYS = [1, 2, 3, 4, 5];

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
