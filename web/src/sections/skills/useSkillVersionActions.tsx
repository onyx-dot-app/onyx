"use client";

import type { SkillVersionResponse } from "@onyx-ai/shared/api";
import { useState, type ReactNode } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, MessageCard, Text, type BadgeProps } from "@opal/components";
import { toast } from "@opal/layouts";
import type { ContainerSizeVariants } from "@opal/types";
import {
  isSkillVersionStale,
  publishPlugin,
  restorePluginVersion,
} from "@/lib/skills/api";
import { hasUnpublishedChanges } from "@/lib/skills/sharing";
import { useSkillLimitCopy } from "@/lib/skills/hooks";
import type { CustomSkill } from "@/lib/skills/types";

const REVIEW_BADGE_COLORS = {
  pending: "pending",
  denied: "error",
  published: "success",
} as const satisfies Record<
  Exclude<SkillVersionResponse["review_status"], "draft">,
  BadgeProps["color"]
>;

interface SkillVersionActionsOptions {
  /** Unset while it loads, or for a user who cannot edit it: no actions. */
  skill: CustomSkill | undefined;
  versions: readonly SkillVersionResponse[];
  /** The author or an organization-wide manager: may publish an update. */
  canPublish: boolean;
  /** The size of Publish update, to match the controls beside it. */
  publishSize: ContainerSizeVariants;
  /** Reloads the skill after a restore or a publish changes it; false when
   * the changed skill did not load, and a restore then resolves to false. */
  onChanged: () => Promise<boolean | void>;
  refreshVersions: () => Promise<SkillVersionResponse[] | undefined>;
  /** Loads the newest version after the stale notice's Reload, and resolves
   * to whether it loaded; the notice stays until it does. By default
   * `onChanged`. */
  reloadStale?: () => Promise<boolean>;
}

export interface SkillVersionActions {
  /** A restore or a publish is running, or a newer version was saved. */
  disabled: boolean;
  /** Shows the stale notice for another change that a newer version
   * refused, such as an edit's save. */
  markStale: () => void;
  /** Resolves to whether the restore finished, changed or not, and the
   * changed skill loaded. */
  restore: (version: SkillVersionResponse) => Promise<boolean>;
  /** Whether this is the current version the caller shows. */
  isCurrent: (version: SkillVersionResponse) => boolean;
  /** The author, date and plugin.json version of a version. */
  details: (version: SkillVersionResponse) => string;
  /** Current, then Published, Pending review or Not approved. */
  badges: (version: SkillVersionResponse) => BadgeProps[];
  /** Publish update, or why this user cannot publish the current version;
   * null when it has nothing to publish. */
  publishControl: ReactNode;
  /** Which version waits for admin review, as the Share dialog says it, or
   * which version an admin did not approve, with the reason. */
  reviewNotice: ReactNode;
  /** Offers Reload after a newer version refused a change. */
  staleNotice: ReactNode;
}

/** Restore, publish and the labels of a skill's versions. */
export default function useSkillVersionActions({
  skill,
  versions,
  canPublish,
  publishSize,
  onChanged,
  refreshVersions,
  reloadStale = async () => (await onChanged()) !== false,
}: SkillVersionActionsOptions): SkillVersionActions {
  const t = useTranslations("skills.modals.versions");
  const editorCopy = useTranslations("skills.editor");
  const shareCopy = useTranslations("skills.modals.share.pendingReview");
  const { describeError } = useSkillLimitCopy();
  const format = useFormatter();
  const [busy, setBusy] = useState(false);
  const [isStale, setIsStale] = useState(false);
  // The current version the caller shows, so Restore and Publish update act
  // on what the user sees; a newer save then comes back as stale.
  const currentVersion = versions.find(
    (version) => version.id === skill?.current_version_id
  );

  async function restore(version: SkillVersionResponse): Promise<boolean> {
    if (!skill || !currentVersion || busy) return false;
    setBusy(true);
    try {
      const restored = await restorePluginVersion(
        skill.id,
        version.id,
        currentVersion.id
      );
      const changed = restored.current_version_id !== currentVersion.id;
      if (!changed) {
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
      }
      const [loaded] = await Promise.all([
        changed ? onChanged() : true,
        refreshVersions(),
      ]);
      return loaded !== false;
    } catch (err) {
      if (isSkillVersionStale(err)) {
        setIsStale(true);
        return false;
      }
      console.error("Failed to restore skill version", err);
      toast.error(describeError(err, t("restore.failedToast")));
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function publishUpdate() {
    if (!skill || !currentVersion || busy) return;
    setBusy(true);
    try {
      const published = await publishPlugin(skill.id, currentVersion.id);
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
      } else {
        toast.warning(
          t("publishUpdate.notPublishedToast", {
            number: currentVersion.version_number,
          })
        );
      }
      await Promise.all([onChanged(), refreshVersions()]);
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

  async function reload() {
    await refreshVersions();
    if (await reloadStale()) setIsStale(false);
  }

  const isPending = currentVersion?.review_status === "pending";
  const hasPublishableChange =
    skill !== undefined &&
    hasUnpublishedChanges(skill) &&
    !isPending &&
    !skill.content_locked;
  const pending = skill?.pending_version_number ?? null;
  const published = skill?.published_version_number ?? null;
  const denied = skill?.denied_review ?? null;
  const muted = (text: string) => (
    <Text font="secondary-body" color="text-03">
      {text}
    </Text>
  );

  return {
    disabled: busy || isStale,
    markStale: () => setIsStale(true),
    restore,
    isCurrent: (version) => version.id === currentVersion?.id,
    details: (version) =>
      [
        version.manifest_version ?? null,
        version.created_by_email ?? t("unknownAuthor"),
        format.dateTime(new Date(version.created_at), {
          dateStyle: "medium",
          timeStyle: "short",
        }),
      ]
        .filter((part): part is string => part !== null)
        .join(" · "),
    badges: (version) => [
      ...(version.id === currentVersion?.id
        ? [{ title: t("currentBadge"), color: "info" as const }]
        : []),
      ...(version.review_status === "draft"
        ? []
        : [
            {
              title: t(`status.${version.review_status}`),
              color: REVIEW_BADGE_COLORS[version.review_status],
            },
          ]),
    ],
    publishControl: !hasPublishableChange ? null : skill.publish_action ===
      "off" ? (
      muted(t("publishUpdate.offNotice"))
    ) : !canPublish ? (
      muted(t("publishUpdate.ownerOnly"))
    ) : (
      <Button
        size={publishSize}
        disabled={busy || isStale || !currentVersion}
        onClick={() => void publishUpdate()}
      >
        {t("publishUpdate.label")}
      </Button>
    ),
    reviewNotice:
      pending !== null
        ? muted(
            published === null
              ? shareCopy("firstPublish", { number: pending })
              : shareCopy("update", { number: pending, published })
          )
        : denied !== null &&
          muted(
            denied.reason === null
              ? t("denied.notice", { number: denied.version_number })
              : t("denied.noticeWithReason", {
                  number: denied.version_number,
                  reason: denied.reason,
                })
          ),
    staleNotice: isStale && (
      <MessageCard
        variant="warning"
        title={editorCopy("staleVersion.title")}
        description={editorCopy("staleVersion.description")}
        rightChildren={
          <Button
            type="button"
            prominence="secondary"
            onClick={() => void reload()}
          >
            {editorCopy("staleVersion.reload.label")}
          </Button>
        }
      />
    ),
  };
}
