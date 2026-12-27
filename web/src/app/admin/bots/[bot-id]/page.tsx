"use client";

import { use } from "react";
import { useTranslations } from "next-intl";
import { ErrorCallout } from "@/components/ErrorCallout";

import SlackChannelConfigsTable from "./SlackChannelConfigsTable";
import { useSlackBot, useSlackChannelConfigsByBot } from "./hooks";
import { ExistingSlackBotForm } from "../SlackBotUpdateForm";
import { SettingsLayouts } from "@opal/layouts";
import { SvgSlack } from "@opal/logos";
import { getErrorMsg } from "@/lib/error";

function SlackBotEditContent({ botId }: { botId: string }) {
  const t = useTranslations("admin.slackBots");
  const {
    data: slackBot,
    error: slackBotError,
    refreshSlackBot,
  } = useSlackBot(Number(botId));

  const {
    data: slackChannelConfigs,
    error: slackChannelConfigsError,
    refreshSlackChannelConfigs,
  } = useSlackChannelConfigsByBot(Number(botId));

  if (slackBotError || !slackBot) {
    return (
      <ErrorCallout
        errorTitle={t("error.generic.title")}
        errorMsg={t("error.fetchBot.message", {
          botId,
          error: getErrorMsg(slackBotError),
        })}
      />
    );
  }

  if (slackChannelConfigsError || !slackChannelConfigs) {
    return (
      <ErrorCallout
        errorTitle={t("error.generic.title")}
        errorMsg={t("error.fetchBot.message", {
          botId,
          error: getErrorMsg(slackChannelConfigsError),
        })}
      />
    );
  }

  return (
    <>
      <ExistingSlackBotForm
        existingSlackBot={slackBot}
        refreshSlackBot={refreshSlackBot}
      />

      <div className="mt-8">
        <SlackChannelConfigsTable
          slackBotId={slackBot.id}
          slackChannelConfigs={slackChannelConfigs}
          refresh={refreshSlackChannelConfigs}
        />
      </div>
    </>
  );
}

export default function Page({
  params,
}: {
  params: Promise<{ "bot-id": string }>;
}) {
  const t = useTranslations("admin.slackBots");
  const unwrappedParams = use(params);
  const botId = Number(unwrappedParams["bot-id"]);
  const { isLoading: isSlackBotLoading } = useSlackBot(botId);
  const { isLoading: isSlackChannelConfigsLoading } =
    useSlackChannelConfigsByBot(botId);

  return (
    <SettingsLayouts.Root
      loading={isSlackBotLoading || isSlackChannelConfigsLoading}
    >
      <SettingsLayouts.Header
        icon={SvgSlack}
        title={t("edit.header.title")}
        cancel
        divider
      />
      <SettingsLayouts.Body>
        <SlackBotEditContent botId={unwrappedParams["bot-id"]} />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
