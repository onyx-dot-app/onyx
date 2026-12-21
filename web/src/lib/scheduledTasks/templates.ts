import {
  SvgBookOpen,
  SvgEye,
  SvgGlobe,
  SvgMessageCircle,
  SvgSun,
  SvgUsers,
} from "@opal/icons";
import {
  SvgGitHub,
  SvgGmail,
  SvgGoogleCalendar,
  SvgHubSpot,
  SvgLinear,
  SvgSlack,
} from "@opal/logos";
import type { IconFunctionComponent } from "@opal/types";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { DailyWeeklyPayload } from "@/lib/scheduledTasks/taskTypes";

export const SCHEDULED_TASK_TEMPLATE_IDS = [
  "morningBriefing",
  "inboxSummary",
  "meetingPrep",
  "slackDigest",
  "prReviewQueue",
  "weeklyShipped",
  "linearTriage",
  "cycleStatus",
  "dealPipeline",
  "customerFeedback",
  "competitorWatch",
  "industryNews",
  "researchDigest",
  "teamUpdate",
] as const;

export type ScheduledTaskTemplateId =
  (typeof SCHEDULED_TASK_TEMPLATE_IDS)[number];

export const SCHEDULED_TASK_TEMPLATE_CATEGORIES = [
  "briefings",
  "engineering",
  "customers",
  "research",
] as const;

export type ScheduledTaskTemplateCategory =
  (typeof SCHEDULED_TASK_TEMPLATE_CATEGORIES)[number];

/** A product of the Onyx integration catalog
 * (`backend/onyx/integrations/integration_catalog.json`). */
export interface TemplateIntegration {
  catalogKey: string;
  /** The product of a catalog entry with more than one, such as Gmail. */
  product?: string;
  /** The brand name, which is not translated. */
  name: string;
}

interface ScheduledTaskTemplate {
  icon: IconFunctionComponent;
  category: ScheduledTaskTemplateCategory;
  /** Local time; 0 = Sunday. */
  schedule: DailyWeeklyPayload;
  integration?: TemplateIntegration;
}

const MONDAY = 1;
const FRIDAY = 5;
export const WEEKDAYS = [1, 2, 3, 4, 5];

const SLACK: TemplateIntegration = { catalogKey: "slack", name: "Slack" };
const GITHUB: TemplateIntegration = { catalogKey: "github", name: "GitHub" };
const LINEAR: TemplateIntegration = { catalogKey: "linear", name: "Linear" };
const HUBSPOT: TemplateIntegration = { catalogKey: "hubspot", name: "HubSpot" };
const GMAIL: TemplateIntegration = {
  catalogKey: "google_workspace",
  product: "gmail",
  name: "Gmail",
};
const GOOGLE_CALENDAR: TemplateIntegration = {
  catalogKey: "google_workspace",
  product: "calendar",
  name: "Google Calendar",
};

/** The suggestions on the scheduled tasks page. The name, description and
 * prompt of each are in `scheduledTasks.templates.<id>`. */
export const SCHEDULED_TASK_TEMPLATES = {
  morningBriefing: {
    icon: SvgSun,
    category: "briefings",
    schedule: { time_of_day: "08:00", weekdays: WEEKDAYS },
  },
  inboxSummary: {
    icon: SvgGmail,
    category: "briefings",
    schedule: { time_of_day: "08:00", weekdays: WEEKDAYS },
    integration: GMAIL,
  },
  meetingPrep: {
    icon: SvgGoogleCalendar,
    category: "briefings",
    schedule: { time_of_day: "07:30", weekdays: WEEKDAYS },
    integration: GOOGLE_CALENDAR,
  },
  slackDigest: {
    icon: SvgSlack,
    category: "briefings",
    schedule: { time_of_day: "09:00", weekdays: WEEKDAYS },
    integration: SLACK,
  },
  prReviewQueue: {
    icon: SvgGitHub,
    category: "engineering",
    schedule: { time_of_day: "09:00", weekdays: WEEKDAYS },
    integration: GITHUB,
  },
  weeklyShipped: {
    icon: SvgGitHub,
    category: "engineering",
    schedule: { time_of_day: "16:00", weekdays: [FRIDAY] },
    integration: GITHUB,
  },
  linearTriage: {
    icon: SvgLinear,
    category: "engineering",
    schedule: { time_of_day: "09:00", weekdays: WEEKDAYS },
    integration: LINEAR,
  },
  cycleStatus: {
    icon: SvgLinear,
    category: "engineering",
    schedule: { time_of_day: "15:00", weekdays: [FRIDAY] },
    integration: LINEAR,
  },
  dealPipeline: {
    icon: SvgHubSpot,
    category: "customers",
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
    integration: HUBSPOT,
  },
  customerFeedback: {
    icon: SvgMessageCircle,
    category: "customers",
    schedule: { time_of_day: "09:00", weekdays: [FRIDAY] },
  },
  competitorWatch: {
    icon: SvgEye,
    category: "customers",
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  industryNews: {
    icon: SvgGlobe,
    category: "research",
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  researchDigest: {
    icon: SvgBookOpen,
    category: "research",
    schedule: { time_of_day: "09:00", weekdays: [MONDAY] },
  },
  teamUpdate: {
    icon: SvgUsers,
    category: "research",
    schedule: { time_of_day: "16:00", weekdays: [FRIDAY] },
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

export function templateIntegration(
  id: ScheduledTaskTemplateId
): TemplateIntegration | undefined {
  const template: ScheduledTaskTemplate = SCHEDULED_TASK_TEMPLATES[id];
  return template.integration;
}

/** Whether an integration is the template's catalog product, also when an
 * admin added it by URL. */
export function isTemplateIntegration(
  integration: Pick<MemberIntegration, "catalog_key" | "products">,
  wanted: TemplateIntegration
): boolean {
  return (
    integration.catalog_key === wanted.catalogKey &&
    (wanted.product === undefined ||
      integration.products.some((product) => product.key === wanted.product))
  );
}
