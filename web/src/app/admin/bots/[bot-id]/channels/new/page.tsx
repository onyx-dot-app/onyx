"use client";

import { useNavigation } from "@opal/navigation";
import { use, useEffect } from "react";
import { useTranslations } from "next-intl";
import { SlackChannelConfigCreationForm } from "@/app/admin/bots/[bot-id]/channels/SlackChannelConfigCreationForm";
import { ErrorCallout } from "@/components/ErrorCallout";

import { SettingsLayouts } from "@opal/layouts";
import { SvgSlack } from "@opal/logos";
import { useDocumentSets } from "@/app/admin/documents/sets/hooks";
import { useAgents } from "@/lib/agents/hooks";
import { useStandardAnswerCategories } from "@/app/ee/admin/standard-answer/hooks";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import type { StandardAnswerCategoryResponse } from "@/components/standardAnswers/getStandardAnswerCategoriesIfEE";

function NewChannelConfigContent({ slackBotId }: { slackBotId: number }) {
  const t = useTranslations("admin.slackBots");
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);

  const { data: documentSets, error: docSetsError } = useDocumentSets();

  const { agents, error: agentsError } = useAgents();

  const { data: standardAnswerCategories, error: stdAnswerError } =
    useStandardAnswerCategories();

  if (docSetsError || !documentSets) {
    return (
      <ErrorCallout
        errorTitle={t("error.generic.title")}
        errorMsg={t("error.fetchDocumentSets.message", {
          error: docSetsError?.message ?? t("error.unknown.message"),
        })}
      />
    );
  }

  if (agentsError) {
    return (
      <ErrorCallout
        errorTitle={t("error.generic.title")}
        errorMsg={t("error.fetchAgents.message", {
          error: agentsError?.message ?? t("error.unknown.message"),
        })}
      />
    );
  }

  const standardAnswerCategoryResponse: StandardAnswerCategoryResponse =
    enterpriseTier
      ? {
          paidEnterpriseFeaturesEnabled: true,
          categories: standardAnswerCategories ?? [],
          error: stdAnswerError
            ? { message: String(stdAnswerError) }
            : undefined,
        }
      : { paidEnterpriseFeaturesEnabled: false };

  return (
    <SlackChannelConfigCreationForm
      slack_bot_id={slackBotId}
      documentSets={documentSets}
      personas={agents}
      standardAnswerCategoryResponse={standardAnswerCategoryResponse}
    />
  );
}

export default function Page(props: { params: Promise<{ "bot-id": string }> }) {
  const t = useTranslations("admin.slackBots");
  const unwrappedParams = use(props.params);
  const navigation = useNavigation();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const { isLoading: isDocSetsLoading } = useDocumentSets();
  const { isLoading: isAgentsLoading } = useAgents();
  const { isLoading: isStdAnswerLoading } = useStandardAnswerCategories();

  const slack_bot_id_raw = unwrappedParams?.["bot-id"] || null;
  const slack_bot_id = slack_bot_id_raw
    ? parseInt(slack_bot_id_raw as string, 10)
    : null;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- redirects to the bot list through the router when the URL has no valid bot id
  useEffect(() => {
    if (!slack_bot_id || isNaN(slack_bot_id)) {
      navigation.go("/admin/bots", { replace: true });
    }
  }, [slack_bot_id, navigation]);

  if (!slack_bot_id || isNaN(slack_bot_id)) {
    return null;
  }

  return (
    <SettingsLayouts.Root
      loading={
        isDocSetsLoading ||
        isAgentsLoading ||
        (enterpriseTier && isStdAnswerLoading)
      }
    >
      <SettingsLayouts.Header
        icon={SvgSlack}
        title={t("newChannel.header.title")}
        divider
        cancel={`/admin/bots/${slack_bot_id}`}
      />
      <SettingsLayouts.Body>
        <NewChannelConfigContent slackBotId={slack_bot_id} />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
