"use client";

import type { SkillVersionResponse } from "@onyx-ai/shared/api";
import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import { IconLoader } from "@opal/loaders";
import { Button, MessageCard, Text, type TableColumn } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import {
  SvgArrowExchange,
  SvgDownload,
  SvgFileText,
  SvgHistory,
} from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { downloadPluginVersion } from "@/lib/skills/api";
import type { CustomSkill } from "@/lib/skills/types";
import AdminTable from "@/sections/customize/AdminTable";
import MoreMenu from "@/sections/customize/MoreMenu";
import VersionFilesModal from "@/sections/modals/skills/VersionFilesModal";
import useSkillVersionActions from "@/sections/skills/useSkillVersionActions";

interface SkillVersionsTabProps {
  skill: CustomSkill;
  /** The author or an organization-wide manager: may publish an update. */
  canPublish: boolean;
  /** Reloads the skill after a restore or a publish changes it. */
  onChanged: () => Promise<void>;
}

interface ShownFiles {
  version: SkillVersionResponse;
  /** The version that was current at the click, to show what `version`
   * changes from it. A later save does not move an open comparison. */
  compareWith?: SkillVersionResponse;
}

/** A plugin's versions with the plugin.json version, author and save time:
 * restore an older one, or publish the current one. Each row's menu
 * shows its files, compares it with the current version and downloads it. */
export default function SkillVersionsTab({
  skill,
  canPublish,
  onChanged,
}: SkillVersionsTabProps) {
  const t = useTranslations("skills.modals.versions");
  const overviewCopy = useTranslations("plugins.member.detail.overview");
  const reviewCopy = useTranslations("skills.reviewRequests");
  const format = useFormatter();
  const [shownFiles, setShownFiles] = useState<ShownFiles | null>(null);
  const {
    data: versions = [],
    error,
    isLoading,
    mutate: refreshVersions,
  } = useSWR<SkillVersionResponse[], Error>(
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

  const current = versions.find((version) => actions.isCurrent(version));
  const columns: TableColumn<SkillVersionResponse>[] = [
    {
      kind: "data",
      field: "version_number",
      title: reviewCopy("columns.version"),
      weight: 34,
      cell: (number, version) => (
        <Content
          title={t("versionLabel", { number })}
          titleMaxLines={1}
          badge={actions.badges(version)}
        />
      ),
    },
    {
      kind: "data",
      field: "manifest_version",
      title: overviewCopy("version"),
      weight: 18,
      truncate: true,
      cell: (manifestVersion) =>
        manifestVersion && (
          <Text
            font="main-ui-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {manifestVersion}
          </Text>
        ),
    },
    {
      kind: "data",
      field: "created_by_email",
      title: reviewCopy("columns.author"),
      weight: 26,
      truncate: true,
      cell: (email) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {email ?? t("unknownAuthor")}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "created_at",
      title: reviewCopy("columns.saved"),
      weight: 22,
      cell: (savedAt) => (
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
          {format.dateTime(new Date(savedAt), {
            dateStyle: "medium",
            timeStyle: "short",
          })}
        </Text>
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      // The current version's row publishes it, as the older rows restore.
      cell: (version) => (
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          gap={1}
          width="auto"
          height="auto"
        >
          {actions.isCurrent(version)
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
              )}
          <MoreMenu
            label={t("menu.label", { number: version.version_number })}
            width={60}
            items={[
              {
                kind: "action",
                id: "files",
                icon: SvgFileText,
                title: t("menu.viewFiles"),
                onSelect: () => setShownFiles({ version }),
              },
              ...(current && !actions.isCurrent(version)
                ? [
                    {
                      kind: "action" as const,
                      id: "compare",
                      icon: SvgArrowExchange,
                      title: t("menu.compare"),
                      onSelect: () =>
                        setShownFiles({ version, compareWith: current }),
                    },
                  ]
                : []),
              {
                kind: "action",
                id: "download",
                icon: SvgDownload,
                title: reviewCopy("download"),
                onSelect: () =>
                  downloadPluginVersion(skill.id, skill.name, version),
              },
            ]}
          />
        </Section>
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
        <AdminTable
          label={t("tableLabel")}
          items={versions}
          columns={columns}
          getRowId={(version) => version.id}
        />
      )}
      {shownFiles && (
        <VersionFilesModal
          pluginId={skill.id}
          name={skill.name}
          version={shownFiles.version}
          compareWith={shownFiles.compareWith}
          onClose={() => setShownFiles(null)}
        />
      )}
    </Section>
  );
}
