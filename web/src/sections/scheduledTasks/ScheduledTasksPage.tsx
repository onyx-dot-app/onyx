"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, SelectCard, Text } from "@opal/components";
import { useSearchableGrid } from "@opal/hooks";
import {
  CardGrid,
  Content,
  ContentAction,
  Section,
  SettingsLayouts,
} from "@opal/layouts";
import { SvgClock, SvgPlus } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { SearchableListBody } from "@/lib/common/components";
import { CUSTOMIZE_ITEM_SELECTOR } from "@/sections/customize/CustomizeLayout";
import {
  useScheduledTaskFormat,
  useScheduledTasks,
} from "@/lib/scheduledTasks/hooks";
import {
  newScheduledTaskFromTemplateHref,
  scheduledTaskHref,
} from "@/lib/scheduledTasks/paths";
import {
  SCHEDULED_TASK_TEMPLATE_CATEGORIES,
  SCHEDULED_TASK_TEMPLATE_IDS,
  SCHEDULED_TASK_TEMPLATES,
  templateIntegration,
} from "@/lib/scheduledTasks/templates";
import ScheduledTasksHeader from "@/sections/scheduledTasks/ScheduledTasksHeader";
import ScheduledTaskMenu from "@/sections/scheduledTasks/ScheduledTaskMenu";
import { TaskStatusBadge } from "@/sections/scheduledTasks/StatusBadges";

/** The Scheduled window's page: the user's tasks, then suggestions that
 * open the new-task form filled in. */
/** The schedule of a card, on the line under its title and description. */
function ScheduleLine({ children }: { children: string }) {
  return (
    <Section
      flexDirection="row"
      alignItems="start"
      height="fit"
      gap={0}
      padding={[0, 2, 2, 2]}
    >
      {/* The width of the icon and its gap, so the line starts where the
          title starts, in each reading direction. */}
      <Section width={1.5} height="fit" shrink={false} />
      <Section grow={1} basis={0} alignItems="stretch" height="fit">
        <Text
          as="p"
          font="secondary-body"
          color="text-03"
          maxLines={1}
          overflowTooltip
        >
          {children}
        </Text>
      </Section>
    </Section>
  );
}

export default function ScheduledTasksPage() {
  const t = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  const fmt = useScheduledTaskFormat();
  const { data, error, isLoading } = useScheduledTasks();
  const [searchQuery, setSearchQuery] = useState("");
  const query = searchQuery.trim().toLowerCase();
  const search = useSearchableGrid({
    query: searchQuery,
    setQuery: setSearchQuery,
    itemSelector: CUSTOMIZE_ITEM_SELECTOR,
  });
  const { gridRef } = search;

  const tasks = (data?.items ?? []).filter((task) =>
    task.name.toLowerCase().includes(query)
  );
  const suggestions = SCHEDULED_TASK_TEMPLATE_IDS.filter((id) =>
    [
      t(`templates.${id}.title`),
      t(`templates.${id}.description`),
      templateIntegration(id)?.name ?? "",
    ].some((text) => text.toLowerCase().includes(query))
  );
  const categories = SCHEDULED_TASK_TEMPLATE_CATEGORIES.map((category) => ({
    category,
    ids: suggestions.filter(
      (id) => SCHEDULED_TASK_TEMPLATES[id].category === category
    ),
  })).filter(({ ids }) => ids.length > 0);

  return (
    <SettingsLayouts.Root
      loading={isLoading}
      // A failed refresh keeps the tasks already shown.
      error={!!error && !data}
      data-testid="ScheduledTasksPage"
    >
      <ScheduledTasksHeader
        search={search}
        query={searchQuery}
        onQueryChange={setSearchQuery}
      />
      <SettingsLayouts.Body>
        {/* The arrow keys move between the rows in here. It has a box, so
            the pointer reaches it and ends keyboard mode. */}
        <Section ref={gridRef} gap={8} alignItems="stretch" height="auto">
          <SearchableListBody
            query={searchQuery}
            hasMatches={tasks.length > 0 || suggestions.length > 0}
            item={t("home.empty")}
            emptyDescription={t("home.noTasks")}
          >
            {tasks.length > 0 && (
              <Section
                gap={3}
                height="fit"
                alignItems="stretch"
                justifyContent="start"
                role="region"
                aria-label={t("home.sections.mine")}
              >
                <Content
                  font="main-content-emphasis"
                  title={t("home.sections.mine")}
                />
                <Section gap={2} alignItems="stretch" height="fit">
                  {tasks.map((task) => (
                    <SelectCard
                      key={task.id}
                      state="filled"
                      padding={2}
                      rounding={4}
                      aria-label={task.name}
                      data-customize-item=""
                      onClick={() => navigation.go(scheduledTaskHref(task.id))}
                    >
                      <Section gap={0} alignItems="stretch" height="fit">
                        <ContentAction
                          font="main-ui-action"
                          icon={SvgClock}
                          title={task.name}
                          description={task.prompt}
                          titleMaxLines={1}
                          descriptionMaxLines={1}
                          padding={2}
                          rightChildren={
                            <Section
                              flexDirection="row"
                              alignItems="center"
                              width="fit"
                              height="fit"
                              gap={0.5}
                              onClick={(event) => event.stopPropagation()}
                            >
                              {task.status !== "ACTIVE" && (
                                <TaskStatusBadge status={task.status} />
                              )}
                              <ScheduledTaskMenu task={task} placement="card" />
                            </Section>
                          }
                        />
                        <ScheduleLine>
                          {task.status === "ACTIVE" && task.next_run_at
                            ? t("home.row.nextRun", {
                                schedule: fmt.schedule(task),
                                time: fmt.relative(task.next_run_at),
                              })
                            : fmt.schedule(task)}
                        </ScheduleLine>
                      </Section>
                    </SelectCard>
                  ))}
                </Section>
              </Section>
            )}
            {suggestions.length > 0 && (
              <Section
                gap={3}
                height="fit"
                alignItems="stretch"
                justifyContent="start"
                role="region"
                aria-label={t("home.sections.suggested")}
              >
                <Content
                  font="main-content-emphasis"
                  title={t("home.sections.suggested")}
                  description={t("home.sections.suggestedDescription")}
                />
                {categories.map(({ category, ids }) => (
                  <Section
                    key={category}
                    gap={1.5}
                    height="fit"
                    alignItems="stretch"
                    justifyContent="start"
                    role="region"
                    aria-label={t(`home.categories.${category}`)}
                  >
                    <Content
                      font="main-ui-action"
                      title={t(`home.categories.${category}`)}
                    />
                    <CardGrid>
                      {ids.map((id) => (
                        <SelectCard
                          key={id}
                          state="empty"
                          padding={2}
                          rounding={4}
                          aria-label={t(`templates.${id}.title`)}
                          data-customize-item=""
                          {...navigation.linkTo(
                            newScheduledTaskFromTemplateHref(id)
                          )}
                          data-testid={`scheduled-task-template-${id}`}
                        >
                          <Section gap={0} alignItems="stretch" height="fit">
                            <ContentAction
                              font="main-ui-action"
                              icon={SCHEDULED_TASK_TEMPLATES[id].icon}
                              title={t(`templates.${id}.title`)}
                              description={t(`templates.${id}.description`)}
                              gapping={0}
                              titleMaxLines={1}
                              descriptionMaxLines={1}
                              padding={2}
                              rightChildren={
                                // The card is the tab stop; the button only repeats
                                // its action.
                                <Button
                                  rightIcon={SvgPlus}
                                  prominence="tertiary"
                                  tabIndex={-1}
                                  {...navigation.linkTo(
                                    newScheduledTaskFromTemplateHref(id)
                                  )}
                                >
                                  {t("home.row.add")}
                                </Button>
                              }
                            />
                            <ScheduleLine>
                              {fmt.schedule({
                                editor_state: {
                                  mode: "daily_weekly",
                                  payload:
                                    SCHEDULED_TASK_TEMPLATES[id].schedule,
                                },
                                human_readable_schedule: "",
                              })}
                            </ScheduleLine>
                          </Section>
                        </SelectCard>
                      ))}
                    </CardGrid>
                  </Section>
                ))}
              </Section>
            )}
          </SearchableListBody>
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
