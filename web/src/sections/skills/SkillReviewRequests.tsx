"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import {
  BasicModalFooter,
  Button,
  InputTextArea,
  MessageCard,
  Modal,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { InputVertical, Section, toast } from "@opal/layouts";
import { SvgBlocks, SvgCheck, SvgDownload, SvgEye, SvgX } from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { downloadPluginVersion, reviewPluginVersion } from "@/lib/skills/api";
import type { SkillReviewRequest } from "@/lib/skills/types";
import { useVersionFiles } from "@/sections/skills/VersionFiles";
import { LIST_PAGE_SIZE } from "@/lib/customize/catalog";

type ReviewDecision = "approve" | "deny";

/** The server's limit on a denial reason: SKILL_REVIEW_REASON_MAX_LENGTH in
 * backend/onyx/server/features/skill/models.py matches it. */
const MAX_REASON_LENGTH = 2000;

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

  async function review(
    request: SkillReviewRequest,
    decision: ReviewDecision,
    reason?: string
  ) {
    if (busy) return;
    const name = request.name ?? t("unnamedSkill");
    setBusy(true);
    try {
      await reviewPluginVersion(
        request.skill_id,
        request.version_id,
        decision,
        reason
      );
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
        <Text
          font="main-ui-action"
          color="text-04"
          maxLines={1}
          overflowTooltip
        >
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
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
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
        <Text font="main-ui-body" color="text-03" maxLines={1} overflowTooltip>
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
                pageSize={LIST_PAGE_SIZE}
                size={2.25}
              />
            </Section>
          </Modal.Body>
          {/* The review stacks on the list, which stays open under it and so
              keeps its page and its sort. Mounted beside the list, the review
              closes the list when it closes. */}
          {reviewing && (
            <SkillReviewModal
              request={reviewing}
              busy={busy}
              onDecide={(decision, reason) =>
                void review(reviewing, decision, reason)
              }
              onClose={() => setReviewing(null)}
            />
          )}
        </Modal.Content>
      </Modal>
    </>
  );
}

interface SkillReviewModalProps {
  request: SkillReviewRequest;
  busy: boolean;
  /** A denial passes the admin's optional reason. */
  onDecide: (decision: ReviewDecision, reason?: string) => void;
  onClose: () => void;
}

/** The version's files beside a viewer of the selected one, as on the skill
 * page. An update marks each file's change from the published version. */
function SkillReviewModal({
  request,
  busy,
  onDecide,
  onClose,
}: SkillReviewModalProps) {
  const t = useTranslations("skills.reviewRequests");
  const versionLabel = useVersionLabel();
  // The deny step asks for an optional reason before the denial.
  const [denying, setDenying] = useState(false);
  const [reason, setReason] = useState("");
  const name = request.name ?? t("unnamedSkill");
  const isUpdate = request.published_version_number !== null;
  const { skill_id: skillId, version_id: versionId } = request;
  const files = useVersionFiles({
    pluginId: skillId,
    versionId,
    compare: isUpdate ? { kind: "published" } : null,
  });
  const close = busy ? undefined : onClose;

  const leaveDeny = busy ? undefined : () => setDenying(false);

  if (denying) {
    return (
      <Modal open onOpenChange={(isOpen) => !isOpen && leaveDeny?.()}>
        <Modal.Content width="sm">
          <Modal.Header
            icon={SvgX}
            title={t("deny.title", { name, number: request.version_number })}
            description={t("deny.description")}
            onClose={leaveDeny}
          />
          <Modal.Body>
            <InputVertical
              withLabel
              title={t("deny.reason.title")}
              suffix="optional"
            >
              <InputTextArea
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                placeholder={t("deny.reason.placeholder")}
                maxLength={MAX_REASON_LENGTH}
                rows={3}
              />
            </InputVertical>
          </Modal.Body>
          <Modal.Footer>
            <BasicModalFooter
              cancel={
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={leaveDeny}
                >
                  {t("deny.back")}
                </Button>
              }
              submit={
                <Button
                  variant="danger"
                  icon={SvgX}
                  disabled={busy}
                  onClick={() => onDecide("deny", reason)}
                >
                  {t("deny.label")}
                </Button>
              }
            />
          </Modal.Footer>
        </Modal.Content>
      </Modal>
    );
  }

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && close?.()}>
      <Modal.Content width="xl" height="full">
        <Modal.Header
          icon={SvgBlocks}
          title={name}
          description={versionLabel(request)}
          onClose={close}
        />
        <Modal.Body height="full" gap={2} alignItems="stretch">
          <Section flexDirection="row" justifyContent="end" height="auto">
            {files.controls}
          </Section>
          {files.node}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            left={
              <Button
                prominence="tertiary"
                icon={SvgDownload}
                onClick={() =>
                  downloadPluginVersion(skillId, name, {
                    id: versionId,
                    version_number: request.version_number,
                  })
                }
              >
                {t("download")}
              </Button>
            }
            cancel={
              <Button
                prominence="secondary"
                variant="danger"
                icon={SvgX}
                disabled={busy}
                onClick={() => setDenying(true)}
              >
                {t("deny.label")}
              </Button>
            }
            submit={
              <Button
                icon={SvgCheck}
                disabled={busy || !files.ready}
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
