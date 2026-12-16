"use client";

import { useState } from "react";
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
import {
  SvgArrowExchange,
  SvgDownload,
  SvgFileText,
  SvgHistory,
  SvgUploadCloud,
} from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { downloadPluginVersion } from "@/lib/skills/api";
import type { CustomSkill, SkillVersion } from "@/lib/skills/types";
import MoreMenu from "@/sections/customize/MoreMenu";
import VersionFilesModal from "@/sections/modals/skills/VersionFilesModal";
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

interface ShownFiles {
  version: SkillVersion;
  /** The version that was current at the click, to show what `version`
   * changes from it. A later save does not move an open comparison. */
  compareWith?: SkillVersion;
}

/** A plugin's versions: upload a new one, restore an older one, or publish
 * the current one. Each row's menu shows its files, compares it with the
 * current version and downloads it. */
export default function SkillVersionsTab({
  skill,
  canPublish,
  onChanged,
  onUpload,
}: SkillVersionsTabProps) {
  const t = useTranslations("skills.modals.versions");
  const pluginCopy = useTranslations("plugins.member.detail.actions");
  const reviewCopy = useTranslations("skills.reviewRequests");
  const [shownFiles, setShownFiles] = useState<ShownFiles | null>(null);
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

  const current = versions.find((version) => actions.isCurrent(version));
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
