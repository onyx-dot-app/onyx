"use client";

import { useTranslations } from "next-intl";
import { SvgCheckSquare, SvgSliders } from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import { useReviewRequests } from "@/lib/skills/hooks";
import { BackLink } from "@/sections/customize/CustomizeDetailLayout";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";
import CustomizePanel from "@/sections/customize/CustomizePanel";
import { useListBack } from "@/sections/customize/useListCrumb";
import SkillPublishingCard from "@/sections/skills/SkillPublishingCard";
import { useReviewRequestsTable } from "@/sections/skills/SkillReviewRequests";

interface PluginRequestsPageProps {
  /** Called after an approve or a deny changes a plugin or a skill. */
  onReviewed: () => void;
}

export function PluginRequestsPage({ onReviewed }: PluginRequestsPageProps) {
  const t = useTranslations("plugins.requests");
  const listCopy = useTranslations("skills.reviewRequests");
  const pluginsBack = useListBack("plugins");
  const { data, error, isLoading, mutate } = useReviewRequests();
  const requests = data ?? [];
  const list = useReviewRequestsTable({
    requests,
    refresh: mutate,
    onReviewed,
  });
  return (
    <CustomizePanel
      back={<BackLink {...pluginsBack} />}
      icon={SvgCheckSquare}
      title={listCopy("title")}
      description={t("description")}
      loading={isLoading}
      // A failed reload keeps the requests that are on the page.
      error={error && !data ? t("loadFailed") : false}
    >
      {requests.length > 0 ? (
        list.table
      ) : (
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("empty.title")}
          description={t("empty.description")}
        />
      )}
      {list.review}
    </CustomizePanel>
  );
}

export function PluginPolicyPage() {
  const t = useTranslations("plugins.policy");
  const pluginsBack = useListBack("plugins");
  return (
    <CustomizePanel
      back={<BackLink {...pluginsBack} />}
      icon={SvgSliders}
      title={t("title")}
      description={t("description")}
      loading={false}
      error={false}
    >
      <SkillPublishingCard />
    </CustomizePanel>
  );
}
