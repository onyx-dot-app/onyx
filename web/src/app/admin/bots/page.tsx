"use client";

import { useNavigation } from "@opal/navigation";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import { ErrorCallout } from "@/components/ErrorCallout";
import { PageLoader } from "@opal/loaders";
import { InstantSSRAutoRefresh } from "@/components/SSRAutoRefresh";
import { SlackBotTable } from "./SlackBotTable";
import { useSlackBots } from "./[bot-id]/hooks";
import { SettingsLayouts } from "@opal/layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { Button } from "@opal/components";
import { SvgPlusCircle } from "@opal/icons";
import { DOCS_ADMINS_PATH } from "@/lib/constants";

const route = ADMIN_ROUTES.SLACK_BOTS;

function Main() {
  const t = useTranslations("admin.slackBots");
  const navigation = useNavigation();
  const { appName } = useSettings();
  const {
    data: slackBots,
    isLoading: isSlackBotsLoading,
    error: slackBotsError,
  } = useSlackBots();

  if (isSlackBotsLoading) {
    return <PageLoader />;
  }

  if (slackBotsError || !slackBots) {
    const errorMsg =
      slackBotsError?.info?.message ||
      slackBotsError?.info?.detail ||
      t("error.unknownOccurred.message");

    return (
      <ErrorCallout
        errorTitle={t("list.error.title")}
        errorMsg={`${errorMsg}`}
      />
    );
  }

  return (
    <div className="mb-8">
      <p className="mb-2 text-sm text-muted-foreground">
        {t("intro.description", { appName })}
      </p>

      <div className="mb-2">
        <ul className="list-disc mt-2 ms-4 text-sm text-muted-foreground">
          <li>{t("intro.autoAnswer.item")}</li>
          <li>{t("intro.documentSets.item")}</li>
          <li>{t("intro.directMessage.item")}</li>
        </ul>
      </div>

      <p className="mb-6 text-sm text-muted-foreground">
        {t.rich("intro.docsPrompt.text", {
          link: (chunks) => (
            <a
              className="text-action-text-link-05 hover:underline"
              href={`${DOCS_ADMINS_PATH}/getting_started/slack_bot_setup`}
              target="_blank"
              rel="noopener noreferrer"
            >
              {chunks}
            </a>
          ),
        })}
      </p>

      <Button
        icon={SvgPlusCircle}
        prominence="secondary"
        {...navigation.linkTo("/admin/bots/new")}
      >
        {t("newBotButton.label")}
      </Button>

      <SlackBotTable slackBots={slackBots} />
    </div>
  );
}

export default function Page() {
  const adminRouteTitle = useAdminRouteTitle();
  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={route.icon}
        title={adminRouteTitle(route)}
        divider
      />
      <SettingsLayouts.Body>
        <InstantSSRAutoRefresh />
        <Main />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
