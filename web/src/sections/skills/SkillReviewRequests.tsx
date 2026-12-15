"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import useSWRImmutable from "swr/immutable";
import { IconLoader } from "@opal/loaders";
import {
  BasicModalFooter,
  Button,
  CodePanel,
  InputTextArea,
  LineItemButton,
  MessageCard,
  Modal,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { InputVertical, Section, SplitCard, toast } from "@opal/layouts";
import {
  SvgBlocks,
  SvgCheck,
  SvgDownload,
  SvgEye,
  SvgFileText,
  SvgX,
} from "@opal/icons";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { downloadPluginVersion, reviewPluginVersion } from "@/lib/skills/api";
import type {
  SkillFileChange,
  SkillReviewRequest,
  SkillVersionPreview,
} from "@/lib/skills/types";
import type { SkillVersionFileResponse } from "@onyx-ai/shared/api";
import { getLanguageFromPath } from "@/lib/codeHighlight/language";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { useCodeLines } from "@/lib/timeline/components/bodies/useCodeLines";
import { SKILL_MD } from "@/sections/customize/SkillBundleEditor";
import {
  firstLines,
  MAX_SHOWN_LINES,
} from "@/sections/customize/SkillFileView";
import PagedList from "@/sections/customize/PagedList";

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
  const [listPage, setListPage] = useState(1);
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
          onDecide={(decision, reason) =>
            void review(reviewing, decision, reason)
          }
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
              <Section alignItems="stretch" height="auto" gap={2}>
                {/* The list closes while one request is in review, so the
                    page lives here and the list comes back on it. */}
                <PagedList
                  items={requests}
                  page={listPage}
                  onPageChange={setListPage}
                >
                  {(shown) => (
                    <Table
                      appearance="list"
                      label={t("title")}
                      items={[...shown]}
                      columns={columns}
                      getRowId={(row) => row.version_id}
                      pageSize={false}
                      size={2.25}
                    />
                  )}
                </PagedList>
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
  const versionCopy = useTranslations("skills.modals.versions");
  const versionLabel = useVersionLabel();
  const [selected, setSelected] = useState(SKILL_MD);
  // The deny step asks for an optional reason before the denial.
  const [denying, setDenying] = useState(false);
  const [reason, setReason] = useState("");
  const name = request.name ?? t("unnamedSkill");
  const isUpdate = request.published_version_number !== null;
  const { skill_id: skillId, version_id: versionId } = request;
  const preview = useSWRImmutable<SkillVersionPreview, Error>(
    SWR_KEYS.pluginVersion(skillId, versionId),
    errorHandlingFetcher
  );
  const changes = useSWRImmutable<SkillFileChange[], Error>(
    isUpdate ? SWR_KEYS.pluginVersionChanges(skillId, versionId) : null,
    errorHandlingFetcher
  );
  const error = preview.error ?? changes.error;
  const ready = preview.data && (!isUpdate || changes.data);
  const close = busy ? undefined : onClose;
  const status = new Map(changes.data?.map((file) => [file.path, file.status]));
  // A skill's preview lists only its supporting files, so its root SKILL.md
  // comes first; a plugin's lists every file it has, a root SKILL.md included.
  const isPlugin = Boolean(preview.data?.plugin);
  const listed = [
    ...(preview.data?.files ?? []),
    ...(changes.data ?? []).filter((file) => file.status === "removed"),
  ]
    .map((file) => file.path)
    .filter((path) => isPlugin || path !== SKILL_MD)
    .sort();
  const paths = isPlugin ? listed : [SKILL_MD, ...listed];
  const shown = paths.includes(selected) ? selected : (paths[0] ?? SKILL_MD);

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
      <Modal.Content width="xl" height="lg">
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
          ) : ready ? (
            <SplitCard
              minHeight={32}
              aside={
                <Section gap={0.25} alignItems="stretch" height="auto">
                  {paths.map((path) => {
                    const change = status.get(path);
                    return (
                      <LineItemButton
                        key={path}
                        icon={SvgFileText}
                        title={path}
                        titleMaxLines={1}
                        description={change && t(`changes.status.${change}`)}
                        state={path === shown ? "selected" : "empty"}
                        selectVariant="select-heavy"
                        onClick={() => setSelected(path)}
                      />
                    );
                  })}
                </Section>
              }
            >
              {status.get(shown) === "removed" ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("files.removedNote")}
                </Text>
              ) : (
                <FileView
                  key={shown}
                  path={shown}
                  url={SWR_KEYS.pluginVersionFile(skillId, versionId, shown)}
                />
              )}
            </SplitCard>
          ) : (
            <Section height="auto" className="min-h-40">
              <IconLoader />
            </Section>
          )}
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
                disabled={busy || !ready}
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

interface FileViewProps {
  path: string;
  url: string;
}

/** A file's diff from the published version when that differs, else its
 * text, highlighted by its extension. Both stop at `MAX_SHOWN_LINES`. */
function FileView({ path, url }: FileViewProps) {
  const t = useTranslations("skills.reviewRequests.files");
  const { data, error } = useSWRImmutable<SkillVersionFileResponse, Error>(
    url,
    errorHandlingFetcher
  );
  const [text, cut] = firstLines(data?.text ?? "");
  const [publishedText, publishedCut] = firstLines(data?.published_text ?? "");
  const lines = useCodeLines(text, getLanguageFromPath(path));
  if (error) {
    return (
      <MessageCard
        variant="error"
        title={t("loadError")}
        description={fetchErrorDetail(error) ?? undefined}
      />
    );
  }
  if (!data) return <IconLoader />;
  if (data.text === null) {
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("notText")}
      </Text>
    );
  }
  return (
    <>
      {data.published_text !== null ? (
        <DiffBody
          title={path}
          oldText={publishedText}
          newText={text}
          copyText={data.text}
        />
      ) : (
        <CodePanel>
          <CodePanel.Header title={path} copyText={data.text} />
          <CodePanel.Lines lineNumbers lines={lines} />
        </CodePanel>
      )}
      {(cut || publishedCut) && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("truncated", { count: MAX_SHOWN_LINES })}
        </Text>
      )}
    </>
  );
}
