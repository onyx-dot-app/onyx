"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import { IconLoader } from "@opal/loaders";
import {
  Button,
  MessageCard,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { Content, Section, toast } from "@opal/layouts";
import { SvgHistory } from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  isSkillVersionStale,
  publishPlugin,
  restorePluginVersion,
} from "@/lib/skills/api";
import { hasUnpublishedChanges } from "@/lib/skills/sharing";
import { usePublishAction, useSkillLimitCopy } from "@/lib/skills/hooks";
import type { CustomSkill, SkillVersion } from "@/lib/skills/types";

interface SkillVersionsTabProps {
  skill: CustomSkill;
  /** The author or an organization-wide manager: may publish an update. */
  canPublish: boolean;
  /** Called after a restore or a publish changes the skill. */
  onChanged: () => void;
  /** Opens a version in the Contents tab; without it, rows do not open. */
  onOpenVersion?: (versionId: string) => void;
}

export default function SkillVersionsTab({
  skill,
  canPublish,
  onChanged,
  onOpenVersion,
}: SkillVersionsTabProps) {
  const skillId = skill.id;
  const t = useTranslations("skills.modals.versions");
  const { describeError } = useSkillLimitCopy();
  const editorCopy = useTranslations("skills.editor");
  const format = useFormatter();
  const [busy, setBusy] = useState(false);
  const [isStale, setIsStale] = useState(false);
  const publishAction = usePublishAction();
  const {
    data: versions = [],
    error,
    isLoading,
    mutate: refreshVersions,
  } = useSWR<SkillVersion[], Error>(
    SWR_KEYS.pluginVersions(skillId),
    errorHandlingFetcher
  );
  const currentVersion = versions.find((version) => version.is_current);

  async function handleRestore(version: SkillVersion) {
    if (!currentVersion || busy) return;
    setBusy(true);
    try {
      const restored = await restorePluginVersion(
        skillId,
        version.id,
        currentVersion.id
      );
      if (restored.current_version_id === currentVersion.id) {
        toast.info(
          t("restore.unchangedToast", { number: version.version_number })
        );
      } else {
        toast.success(
          t("restore.successToast", {
            number: version.version_number,
            newNumber: restored.current_version_number ?? 0,
          })
        );
        onChanged();
      }
      await refreshVersions();
    } catch (err) {
      if (isSkillVersionStale(err)) {
        setIsStale(true);
        return;
      }
      console.error("Failed to restore skill version", err);
      toast.error(describeError(err, t("restore.failedToast")));
    } finally {
      setBusy(false);
    }
  }

  async function handlePublishUpdate() {
    if (!currentVersion || busy) return;
    setBusy(true);
    try {
      const published = await publishPlugin(skillId, currentVersion.id);
      if (
        published.published_version_number === currentVersion.version_number
      ) {
        toast.success(
          t("publishUpdate.successToast", {
            number: currentVersion.version_number,
          })
        );
      } else if (
        published.pending_version_number === currentVersion.version_number
      ) {
        toast.info(
          t("publishUpdate.sentForReviewToast", {
            number: currentVersion.version_number,
          })
        );
      }
      onChanged();
      await refreshVersions();
    } catch (err) {
      if (isSkillVersionStale(err)) {
        setIsStale(true);
        return;
      }
      console.error("Failed to publish skill update", err);
      toast.error(
        err instanceof Error ? err.message : t("publishUpdate.failedToast")
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleReloadStale() {
    await refreshVersions();
    onChanged();
    setIsStale(false);
  }

  const unpublishedChanges = hasUnpublishedChanges(skill);
  const isPending = versions.some(
    (version) => version.is_current && version.review_status === "pending"
  );

  const locked = skill.content_locked;

  function restoreButton(version: SkillVersion) {
    if (version.is_current || locked) return null;
    return (
      <Button
        prominence="secondary"
        size="sm"
        icon={SvgHistory}
        disabled={busy || isStale}
        aria-label={t("restore.ariaLabel", { number: version.version_number })}
        onClick={() => void handleRestore(version)}
      >
        {t("restore.label")}
      </Button>
    );
  }

  // The current version's row publishes it, as the older rows restore.
  function publishControl() {
    if (!canPublish || !unpublishedChanges || isPending || locked) return null;
    if (publishAction === "off")
      return (
        <Text font="secondary-body" color="text-03">
          {t("publishUpdate.offNotice")}
        </Text>
      );
    return (
      <Button
        size="sm"
        disabled={busy || isStale || !currentVersion}
        onClick={() => void handlePublishUpdate()}
      >
        {t("publishUpdate.label")}
      </Button>
    );
  }

  function versionDetails(version: SkillVersion): string {
    return [
      version.manifest_version,
      version.created_by_email ?? t("unknownAuthor"),
      format.dateTime(new Date(version.created_at), {
        dateStyle: "medium",
        timeStyle: "short",
      }),
    ]
      .filter((part): part is string => part !== null)
      .join(" · ");
  }

  const columns: TableColumn<SkillVersion>[] = [
    {
      kind: "display",
      id: "version",
      width: { weight: 100 },
      cell: (version) => (
        <Content
          title={t("versionLabel", { number: version.version_number })}
          titleMaxLines={1}
          badge={[
            ...(version.is_current
              ? [{ title: t("currentBadge"), color: "info" as const }]
              : []),
            ...(version.review_status === "draft"
              ? []
              : [
                  version.review_status === "published"
                    ? {
                        title: t("status.published"),
                        color: "success" as const,
                      }
                    : { title: t("status.pending"), color: "pending" as const },
                ]),
          ]}
          description={versionDetails(version)}
          descriptionMaxLines={1}
        />
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      showSorting: false,
      cell: (version) =>
        version.is_current ? publishControl() : restoreButton(version),
    },
  ];

  if (isLoading) {
    return (
      <Section height="auto" className="min-h-40">
        <IconLoader />
      </Section>
    );
  }

  if (error) {
    return (
      <MessageCard
        outerPadding={1}
        innerPadding={1}
        variant="error"
        title={t("loadError.title")}
        description={t("loadError.description")}
      />
    );
  }

  return (
    <Section gap={4} height="auto" alignItems="stretch">
      {isStale && (
        <MessageCard
          variant="warning"
          title={editorCopy("staleVersion.title")}
          description={editorCopy("staleVersion.description")}
          rightChildren={
            <Button
              type="button"
              prominence="secondary"
              onClick={() => void handleReloadStale()}
            >
              {editorCopy("staleVersion.reload.label")}
            </Button>
          }
        />
      )}
      {locked && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("locked")}
        </Text>
      )}
      <Table
        appearance="list"
        header={false}
        label={t("tableLabel")}
        items={versions}
        columns={columns}
        getRowId={(version) => version.id}
        pageSize={false}
        onRowClick={
          onOpenVersion ? (version) => onOpenVersion(version.id) : undefined
        }
        getRowLabel={(version) => t("open", { number: version.version_number })}
      />
    </Section>
  );
}
