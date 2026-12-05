"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import {
  Badge,
  BasicModalFooter,
  Button,
  CodePanel,
  MessageCard,
  Modal,
  Table,
  Text,
  type BadgeProps,
  type TableColumn,
} from "@opal/components";
import { ContentAction, Section, toast } from "@opal/layouts";
import { SvgBlocks, SvgCheck, SvgEye, SvgFileText, SvgX } from "@opal/icons";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { reviewPluginVersion } from "@/lib/skills/api";
import type {
  SkillBundleFile,
  SkillDiffLine,
  SkillFileChange,
  SkillReviewRequest,
  SkillVersionChanges,
  SkillVersionPreview,
} from "@/lib/skills/types";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { SkillInstructionsPanel } from "@/sections/modals/SkillPreviewModal";
import { SKILL_MD } from "@/sections/customize/SkillBundleEditor";

type ReviewDecision = "approve" | "deny";

function useVersionLabel(): (request: SkillReviewRequest) => string {
  const t = useTranslations("skills.reviewRequests");
  return (request) =>
    request.published_version_number === null
      ? t("version.firstPublish", { number: request.version_number })
      : t("version.update", {
          number: request.version_number,
          published: request.published_version_number,
        });
}

interface SkillReviewRequestsProps {
  /** Called after an approve or a deny changes a skill. */
  onReviewed: () => void;
}

export default function SkillReviewRequests({
  onReviewed,
}: SkillReviewRequestsProps) {
  const t = useTranslations("skills.reviewRequests");
  const versionCopy = useTranslations("skills.modals.versions");
  const format = useFormatter();
  const versionLabel = useVersionLabel();
  const [listOpen, setListOpen] = useState(false);
  const [reviewing, setReviewing] = useState<SkillReviewRequest | null>(null);
  const [busy, setBusy] = useState(false);
  const {
    data: requests,
    error,
    isLoading,
    mutate: refreshRequests,
  } = useSWR<SkillReviewRequest[], Error>(
    SWR_KEYS.pluginReviewRequests,
    errorHandlingFetcher
  );

  async function review(request: SkillReviewRequest, decision: ReviewDecision) {
    if (busy) return;
    const name = request.name ?? t("unnamedSkill");
    setBusy(true);
    try {
      await reviewPluginVersion(request.skill_id, request.version_id, decision);
      toast.success(
        decision === "approve"
          ? t("approvedToast", { name, number: request.version_number })
          : t("deniedToast", { name, number: request.version_number })
      );
      setReviewing(null);
      onReviewed();
    } catch (err) {
      console.error(`Failed to ${decision} skill publish request`, err);
      toast.error(err instanceof Error ? err.message : t("failedToast"));
    } finally {
      setBusy(false);
      const remaining = await refreshRequests();
      if (!remaining?.length) setListOpen(false);
    }
  }

  const columns: TableColumn<SkillReviewRequest>[] = [
    {
      kind: "data",
      field: "name",
      title: t("columns.skill"),
      weight: 26,
      truncate: true,
      cell: (name) => (
        <Text font="main-ui-action" color="text-04" maxLines={1}>
          {name ?? t("unnamedSkill")}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "version_number",
      title: t("columns.version"),
      weight: 26,
      cell: (_versionNumber, row) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {versionLabel(row)}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "author_email",
      title: t("columns.author"),
      weight: 24,
      truncate: true,
      cell: (email) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
          {email ?? versionCopy("unknownAuthor")}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "version_created_at",
      title: t("columns.saved"),
      weight: 20,
      cell: (savedAt) => (
        <Text font="main-ui-body" color="text-03" maxLines={1}>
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
      cell: (row) => (
        <Button
          size="sm"
          prominence="secondary"
          icon={SvgEye}
          disabled={busy}
          aria-label={t("review.ariaLabel", {
            name: row.name ?? t("unnamedSkill"),
          })}
          onClick={() => setReviewing(row)}
        >
          {t("review.label")}
        </Button>
      ),
    },
  ];

  if (isLoading || error || !requests || requests.length === 0) return null;

  return (
    <>
      <MessageCard
        variant="info"
        title={t("banner.title", { count: requests.length })}
        description={t("description")}
        rightChildren={
          <Button prominence="secondary" onClick={() => setListOpen(true)}>
            {t("banner.review")}
          </Button>
        }
      />
      {reviewing ? (
        <SkillReviewModal
          request={reviewing}
          busy={busy}
          onDecide={(decision) => void review(reviewing, decision)}
          onClose={() => setReviewing(null)}
        />
      ) : (
        <Modal open={listOpen} onOpenChange={setListOpen}>
          <Modal.Content width="lg">
            <Modal.Header
              icon={SvgBlocks}
              title={t("title")}
              description={t("description")}
              onClose={() => setListOpen(false)}
            />
            <Modal.Body>
              <Section alignItems="stretch" height="auto">
                <Table
                  appearance="list"
                  label={t("title")}
                  items={requests}
                  columns={columns}
                  getRowId={(row) => row.version_id}
                  pageSize={false}
                  size={2.25}
                />
              </Section>
            </Modal.Body>
          </Modal.Content>
        </Modal>
      )}
    </>
  );
}

interface SkillReviewModalProps {
  request: SkillReviewRequest;
  busy: boolean;
  onDecide: (decision: ReviewDecision) => void;
  onClose: () => void;
}

/** An update shows its changes from the published version; a first publish
 * shows the whole version. A version never changes, so neither goes stale. */
function SkillReviewModal({
  request,
  busy,
  onDecide,
  onClose,
}: SkillReviewModalProps) {
  const t = useTranslations("skills.reviewRequests");
  const versionCopy = useTranslations("skills.modals.versions");
  const modalCopy = useTranslations("skills.modals");
  const versionLabel = useVersionLabel();
  const name = request.name ?? t("unnamedSkill");
  const isUpdate = request.published_version_number !== null;
  const { skill_id: skillId, version_id: versionId } = request;
  const preview = useSWRImmutable<SkillVersionPreview, Error>(
    isUpdate ? null : SWR_KEYS.pluginVersion(skillId, versionId),
    errorHandlingFetcher
  );
  const changes = useSWRImmutable<SkillVersionChanges, Error>(
    isUpdate ? SWR_KEYS.pluginVersionChanges(skillId, versionId) : null,
    errorHandlingFetcher
  );
  const error = preview.error ?? changes.error;
  const close = busy ? undefined : onClose;

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && close?.()}>
      <Modal.Content width="lg" height="lg">
        <Modal.Header
          icon={SvgBlocks}
          title={name}
          description={versionLabel(request)}
          onClose={close}
        />
        <Modal.Body>
          {error ? (
            <MessageCard
              outerPadding={1}
              innerPadding={1}
              variant="error"
              title={versionCopy("preview.loadError.title")}
              description={
                fetchErrorDetail(error) ?? versionCopy("loadError.description")
              }
            />
          ) : changes.data ? (
            <Section gap={4} height="auto" alignItems="stretch">
              {changes.data.skill_md?.length ? (
                <SkillMdDiff lines={changes.data.skill_md} />
              ) : null}
              <FileList files={changes.data.files} />
            </Section>
          ) : preview.data ? (
            <Section gap={4} height="auto" alignItems="stretch">
              <SkillInstructionsPanel
                instructionsMarkdown={
                  preview.data.instructions_markdown ||
                  modalCopy("preview.noInstructions.message")
                }
                frontmatter={
                  preview.data.frontmatter || {
                    name,
                    description: preview.data.description,
                  }
                }
              />
              <FileList
                files={preview.data.files.filter((f) => f.path !== SKILL_MD)}
              />
            </Section>
          ) : (
            <Section height="auto" className="min-h-40">
              <IconLoader />
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                variant="danger"
                icon={SvgX}
                disabled={busy}
                onClick={() => onDecide("deny")}
              >
                {t("deny.label")}
              </Button>
            }
            submit={
              <Button
                icon={SvgCheck}
                disabled={busy || !(preview.data ?? changes.data)}
                onClick={() => onDecide("approve")}
              >
                {t("approve.label")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}

interface SkillMdDiffProps {
  lines: SkillDiffLine[];
}

function SkillMdDiff({ lines }: SkillMdDiffProps) {
  const t = useTranslations("skills.reviewRequests.changes");
  const count = (kind: SkillDiffLine["kind"]) =>
    lines.filter((line) => line.kind === kind).length;
  return (
    <CodePanel>
      <CodePanel.Header
        title={SKILL_MD}
        rightChildren={
          <Text font="secondary-mono" color="text-03">
            {t("lineStats", {
              added: count("added"),
              removed: count("removed"),
            })}
          </Text>
        }
      />
      <CodePanel.Lines
        lineNumbers
        markers
        grow
        lines={lines.map((line) =>
          line.kind === "skip"
            ? { kind: "note", content: t("fromLine", { number: line.number }) }
            : { kind: line.kind, content: line.text, number: line.number }
        )}
      />
    </CodePanel>
  );
}

const CHANGE_COLORS: Record<SkillFileChange["status"], BadgeProps["color"]> = {
  added: "success",
  removed: "error",
  modified: "info",
};

interface FileListProps {
  files: readonly (SkillBundleFile | SkillFileChange)[];
}

/** Supporting files, with each one's change when the rows are changes. */
function FileList({ files }: FileListProps) {
  const t = useTranslations("skills.reviewRequests");
  const formatBytes = useFormatBytes();
  if (files.length === 0) return null;
  return (
    <Section gap={1} height="auto" alignItems="stretch">
      <Text as="p" font="main-ui-action" color="text-04">
        {t("files.title")}
      </Text>
      {files.map((file) => (
        <ContentAction
          key={file.path}
          icon={SvgFileText}
          title={file.path}
          description={formatBytes(file.size)}
          font="main-ui-body"
          padding={0.5}
          rightChildren={
            "status" in file && (
              // The slot stretches to the row; keep the badge its own height.
              <Section width="fit" height="full" justifyContent="center">
                <Badge
                  title={t(`changes.status.${file.status}`)}
                  color={CHANGE_COLORS[file.status]}
                />
              </Section>
            )
          }
        />
      ))}
    </Section>
  );
}
