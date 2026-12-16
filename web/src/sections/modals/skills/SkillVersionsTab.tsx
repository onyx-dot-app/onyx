"use client";

import { useTranslations } from "next-intl";
import useSWR from "swr";
import { IconLoader } from "@opal/loaders";
import {
  Button,
  MessageCard,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { SvgHistory, SvgUploadCloud } from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { CustomSkill, SkillVersion } from "@/lib/skills/types";
import useSkillVersionActions from "@/sections/skills/useSkillVersionActions";
import { LIST_PAGE_SIZE } from "@/lib/customize/catalog";

interface SkillVersionsTabProps {
  skill: CustomSkill;
  /** The author or an organization-wide manager: may publish an update. */
  canPublish: boolean;
  /** Reloads the skill after a restore or a publish changes it. */
  onChanged: () => Promise<void>;
  /** Opens the upload of a new version; none when the plugin takes none. */
  onUpload?: () => void;
}

/** A plugin's versions: upload a new one, restore an older one, or publish
 * the current one. */
export default function SkillVersionsTab({
  skill,
  canPublish,
  onChanged,
  onUpload,
}: SkillVersionsTabProps) {
  const t = useTranslations("skills.modals.versions");
  const pluginCopy = useTranslations("plugins.member.detail.actions");
  const {
    data: versions = [],
    error,
    isLoading,
    mutate: refreshVersions,
  } = useSWR<SkillVersion[], Error>(
    SWR_KEYS.pluginVersions(skill.id),
    errorHandlingFetcher
  );
  const actions = useSkillVersionActions({
    skill,
    versions,
    canPublish,
    // Like Restore in the other rows.
    publishSize: "sm",
    onChanged,
    refreshVersions,
  });
  const locked = skill.content_locked;

  const columns: TableColumn<SkillVersion>[] = [
    {
      kind: "display",
      id: "version",
      width: { weight: 100 },
      cell: (version) => (
        <Content
          title={t("versionLabel", { number: version.version_number })}
          titleMaxLines={1}
          badge={actions.badges(version)}
          description={actions.details(version)}
          descriptionMaxLines={1}
        />
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      // The current version's row publishes it, as the older rows restore.
      cell: (version) =>
        actions.isCurrent(version)
          ? actions.publishControl
          : !locked && (
              <Button
                prominence="secondary"
                size="sm"
                icon={SvgHistory}
                disabled={actions.disabled}
                aria-label={t("restore.ariaLabel", {
                  number: version.version_number,
                })}
                onClick={() => void actions.restore(version)}
              >
                {t("restore.label")}
              </Button>
            ),
    },
  ];

  return (
    <Section gap={4} height="auto" alignItems="stretch">
      {actions.staleNotice}
      {actions.reviewNotice}
      {locked && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("locked")}
        </Text>
      )}
      {/* An upload does not need the history, so it stays while the history
          loads or fails. */}
      {onUpload && (
        <Section flexDirection="row" justifyContent="end" height="auto">
          <Button
            prominence="secondary"
            icon={SvgUploadCloud}
            disabled={actions.disabled}
            onClick={onUpload}
          >
            {pluginCopy("uploadVersion")}
          </Button>
        </Section>
      )}
      {isLoading ? (
        <Section height="auto" className="min-h-40">
          <IconLoader />
        </Section>
      ) : error ? (
        <MessageCard
          outerPadding={1}
          innerPadding={1}
          variant="error"
          title={t("loadError.title")}
          description={t("loadError.description")}
        />
      ) : (
        <Table
          appearance="list"
          header={false}
          label={t("tableLabel")}
          items={versions}
          columns={columns}
          getRowId={(version) => version.id}
          pageSize={LIST_PAGE_SIZE}
        />
      )}
    </Section>
  );
}
