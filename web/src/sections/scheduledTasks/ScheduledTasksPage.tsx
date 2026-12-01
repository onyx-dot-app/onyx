"use client";

import { useTranslations } from "next-intl";
import { SelectCard } from "@opal/components";
import {
  CardGrid,
  Content,
  IllustrationContent,
  PageCenter,
  Section,
  SettingsLayouts,
} from "@opal/layouts";
import { SvgLongWait } from "@opal/illustrations";
import { useNavigation } from "@opal/navigation";
import { newScheduledTaskFromTemplateHref } from "@/lib/scheduledTasks/paths";
import {
  SCHEDULED_TASK_TEMPLATE_IDS,
  SCHEDULED_TASK_TEMPLATES,
} from "@/lib/scheduledTasks/templates";

/** The Scheduled window's page: suggestions that open the new-task form
 * filled in. The sidebar lists the user's tasks. */
export default function ScheduledTasksPage() {
  const t = useTranslations("scheduledTasks.home");
  const tTemplates = useTranslations("scheduledTasks.templates");
  const navigation = useNavigation();
  return (
    <SettingsLayouts.Root width="md">
      <SettingsLayouts.Body>
        <PageCenter>
          <Section gap={1.5} height="auto">
            <IllustrationContent
              illustration={SvgLongWait}
              title={t("title")}
              description={t("description")}
            />
            <CardGrid>
              {SCHEDULED_TASK_TEMPLATE_IDS.map((id) => (
                <SelectCard
                  key={id}
                  role="button"
                  tabIndex={0}
                  aria-label={tTemplates(`${id}.title`)}
                  state="empty"
                  border="dashed"
                  padding={3}
                  onClick={() =>
                    navigation.go(newScheduledTaskFromTemplateHref(id))
                  }
                  data-testid={`scheduled-task-template-${id}`}
                >
                  <Content
                    icon={SCHEDULED_TASK_TEMPLATES[id].icon}
                    title={tTemplates(`${id}.title`)}
                    description={tTemplates(`${id}.description`)}
                  />
                </SelectCard>
              ))}
            </CardGrid>
          </Section>
        </PageCenter>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
