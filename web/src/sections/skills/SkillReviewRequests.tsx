"use client";

import { useState, type ReactNode } from "react";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  InputTextArea,
  MessageCard,
  Modal,
  Text,
  type TableColumn,
} from "@opal/components";
import { InputVertical, Section, toast } from "@opal/layouts";
import { SvgBlocks, SvgCheck, SvgDownload, SvgEye, SvgX } from "@opal/icons";
import SvgNoResult from "@opal/illustrations/no-result";
import { downloadPluginVersion, reviewPluginVersion } from "@/lib/skills/api";
import { useReviewRequests } from "@/lib/skills/hooks";
import type { SkillReviewRequest } from "@/lib/skills/types";
import { useVersionFiles } from "@/sections/skills/VersionFiles";
import { searchItems } from "@/lib/customize/catalog";
import AdminTable from "@/sections/customize/AdminTable";
import { CustomizeEmpty } from "@/sections/customize/CustomizeList";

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

interface ReviewRequestsTableOptions {
  requests: SkillReviewRequest[];
  /** Reads the requests again and gives them back. */
  refresh: () => Promise<SkillReviewRequest[] | undefined>;
  /** Called after an approve or a deny changes a skill or a plugin. */
  onReviewed: () => void;
  /** Called when a review leaves no request. */
  onEmpty?: () => void;
}

interface ReviewRequestsTable {
  table: ReactNode;
  /** The review of one request, or null. A list in a modal mounts it inside
   * its own content: beside the list, the review closes the list when it
   * closes. */
  review: ReactNode;
}

interface RequestsTableProps {
  requests: SkillReviewRequest[];
  columns: TableColumn<SkillReviewRequest>[];
}

/** The requests that a search over the name and the author leaves. It holds
 * the search, so a dialog that closes starts its next search empty. */
function RequestsTable({ requests, columns }: RequestsTableProps) {
  const t = useTranslations("skills.reviewRequests");
  const versionCopy = useTranslations("skills.modals.versions");
  const emptyCopy = useTranslations("skills.page.empty.noMatches");
  const locale = useLocale();
  const [query, setQuery] = useState("");
  const shown = searchItems(
    requests,
    query,
    locale,
    (request) =>
      `${request.name ?? t("unnamedSkill")}\n${request.author_email ?? versionCopy("unknownAuthor")}`
  );
  return (
    <AdminTable
      label={t("title")}
      items={[...shown]}
      columns={columns}
      getRowId={(row) => row.version_id}
      search={{
        value: query,
        onChange: setQuery,
        placeholder: t("search"),
      }}
      emptyState={
        <CustomizeEmpty
          illustration={SvgNoResult}
          title={t("noMatches")}
          description={emptyCopy("description")}
        />
      }
    />
  );
}

/** The publish requests as a table with a search, and the review dialog of
 * one of them. */
export function useReviewRequestsTable({
  requests,
  refresh,
  onReviewed,
  onEmpty,
}: ReviewRequestsTableOptions): ReviewRequestsTable {
  const t = useTranslations("skills.reviewRequests");
  const tableCopy = useTranslations("skills.adminTable");
  const versionCopy = useTranslations("skills.modals.versions");
  const format = useFormatter();
  const versionLabel = useVersionLabel();
  const [reviewing, setReviewing] = useState<SkillReviewRequest | null>(null);
  const [busy, setBusy] = useState(false);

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
      const remaining = await refresh();
      // A request that someone else reviewed first is gone from the list. The
      // admin can open another request while the list reloads, which stays.
      if (!remaining?.some((left) => left.version_id === request.version_id))
        setReviewing((open) =>
          open?.version_id === request.version_id ? null : open
        );
      if (!remaining?.length) onEmpty?.();
    }
  }

  const columns: TableColumn<SkillReviewRequest>[] = [
    {
      kind: "data",
      field: "name",
      // A request is for a skill or for a plugin.
      title: tableCopy("columns.name"),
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

  return {
    table: <RequestsTable requests={requests} columns={columns} />,
    review: reviewing && (
      <SkillReviewModal
        request={reviewing}
        busy={busy}
        onDecide={(decision, reason) =>
          void review(reviewing, decision, reason)
        }
        onClose={() => setReviewing(null)}
      />
    ),
  };
}

interface SkillReviewRequestsProps {
  /** Called after an approve or a deny changes a skill or a plugin. */
  onReviewed: () => void;
}

/** A banner that counts the publish requests and opens them in a dialog. */
export default function SkillReviewRequests({
  onReviewed,
}: SkillReviewRequestsProps) {
  const t = useTranslations("skills.reviewRequests");
  const [listOpen, setListOpen] = useState(false);
  const { data, error, isLoading, mutate } = useReviewRequests();
  const requests = data ?? [];
  const list = useReviewRequestsTable({
    requests,
    refresh: mutate,
    onReviewed,
    onEmpty: () => setListOpen(false),
  });

  if (isLoading || error || requests.length === 0) return null;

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
              {list.table}
            </Section>
          </Modal.Body>
          {list.review}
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
