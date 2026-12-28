"use client";

import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import type { UseSearchableGridReturn } from "@opal/hooks";
import { SvgClock, SvgEdit, SvgPlus } from "@opal/icons";
import { SettingsLayouts, toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { GridSearchInput } from "@/lib/common/components";
import { Logo } from "@/lib/app/components/Logo";
import {
  handOffScheduledTaskToChat,
  NEW_SCHEDULED_TASK_PATH,
} from "@/lib/scheduledTasks/paths";
import { useSettings } from "@/lib/settings/hooks";

interface ScheduledTasksHeaderProps {
  /** From `useSearchableGrid`, which also gives the list its `gridRef`. */
  search: UseSearchableGridReturn;
  query: string;
  onQueryChange: (query: string) => void;
}

/** The header of the automations list. The page and its loading state render
 * it, so the loading state shows the same button as the page. */
export default function ScheduledTasksHeader({
  search,
  query,
  onQueryChange,
}: ScheduledTasksHeaderProps) {
  const t = useTranslations("scheduledTasks");
  const navigation = useNavigation();
  const { appName } = useSettings();
  return (
    <SettingsLayouts.Header
      icon={SvgClock}
      title={t("home.title")}
      description={t("home.description")}
      stackActionsOnMobile
      actions={[
        <Dropdown key="primary" align="end" width={60}>
          <Dropdown.Trigger asChild>
            <Button
              icon={SvgPlus}
              // The full name, for a reader that does not see the page's title.
              aria-label={t("list.new")}
              data-testid="new-scheduled-task"
            >
              {t("list.newShort")}
            </Button>
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("list.new")}
            items={[
              {
                kind: "action",
                id: "scratch",
                icon: SvgEdit,
                title: t("list.fromScratch.title"),
                description: t("list.fromScratch.description"),
                onSelect: () => navigation.go(NEW_SCHEDULED_TASK_PATH),
              },
              {
                kind: "action",
                id: "build",
                icon: Logo,
                title: t("buildWithChat.button", { appName }),
                description: t("buildWithChat.description", { appName }),
                onSelect: () => {
                  const href = handOffScheduledTaskToChat(
                    t("buildWithChat.prompt")
                  );
                  if (href) navigation.go(href);
                  else toast.error(t("buildWithChat.handoffFailed"));
                },
              },
            ]}
          />
        </Dropdown>,
      ]}
    >
      <GridSearchInput
        search={search}
        value={query}
        onChange={onQueryChange}
        item={t("home.empty")}
        label={t("home.search")}
      />
    </SettingsLayouts.Header>
  );
}
