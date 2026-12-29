"use client";

import { useEffect, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import { useLocale, useTranslations } from "next-intl";
import type {
  HostedPageCommentView,
  HostedPageRole,
  PaginatedReturnHostedPageCommentView,
} from "@onyx-ai/shared/api";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import {
  Badge,
  Button,
  CharacterCount,
  EmptyMessageCard,
  InputTextArea,
  OnyxLoader,
  Pagination,
  Text,
  useCreateModal,
} from "@opal/components";
import {
  SvgCheckCircle,
  SvgMessageCircle,
  SvgRefreshCw,
  SvgTrash,
  SvgX,
} from "@opal/icons";
import { ConfirmationModalLayout, Section, toast } from "@opal/layouts";
import { useOverflow } from "@opal/hooks";
import { timeAgo } from "@opal/time";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  FetchError,
} from "@/lib/fetcher";
import {
  addHostedPageComment,
  deleteHostedPageComment,
  HOSTED_PAGE_COMMENT_MAX_CHARS,
  setHostedPageCommentResolved,
} from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";

const PAGE_SIZE = 25;
const PANEL_WIDTH_REM = 22;
// One comment shows this many lines until its reader asks for more, so a
// long comment cannot push the others out of the panel.
const COMMENT_MAX_LINES = 8;

interface PageCommentProps {
  comment: HostedPageCommentView;
  canResolve: boolean;
  disabled: boolean;
  onResolve: (resolved: boolean) => void;
  onDelete: () => void;
}

function PageComment({
  comment,
  canResolve,
  disabled,
  onResolve,
  onDelete,
}: PageCommentProps) {
  const t = useTranslations("chat.hostedPage.comments");
  const locale = useLocale();
  const resolved = comment.resolved_at !== null;
  const [expanded, setExpanded] = useState(false);
  const [body, setBody] = useState<HTMLElement | null>(null);
  const isCut = useOverflow(body);
  return (
    <Section
      role="listitem"
      alignItems="stretch"
      height="fit"
      gap={1}
      padding={[3, 0]}
      className="border-b border-border-01"
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="start"
        height="fit"
        gap={2}
      >
        <Section alignItems="start" height="fit" gap={0} grow={1} basis={0}>
          <Text as="p" font="main-ui-action" maxLines={1} overflowTooltip>
            {comment.author_email === null
              ? t("deletedAuthor.label")
              : stripBidiControls(comment.author_email)}
          </Text>
          <Text as="p" font="secondary-body" color="text-03">
            {timeAgo(comment.created_at, locale) ?? ""}
          </Text>
        </Section>
        {resolved && (
          <Badge
            color="success"
            size={5}
            icon={SvgCheckCircle}
            title={t("resolved.label")}
            tooltip={
              comment.resolved_by_email === null
                ? undefined
                : t("resolved.byTooltip", {
                    email: stripBidiControls(comment.resolved_by_email),
                  })
            }
          />
        )}
      </Section>
      {/* A string child of Text is plain text: no markdown and no HTML. */}
      <div className="whitespace-pre-wrap" dir="auto">
        <Text
          ref={setBody}
          as="p"
          color={resolved ? "text-03" : "text-04"}
          wordWrap="wrap-anywhere"
          maxLines={expanded ? undefined : COMMENT_MAX_LINES}
        >
          {stripBidiControls(comment.content)}
        </Text>
      </div>
      {(isCut || expanded) && (
        <Section flexDirection="row" justifyContent="start" height="fit">
          <Button
            size="sm"
            prominence="tertiary"
            aria-expanded={expanded}
            onClick={() => setExpanded((shown) => !shown)}
          >
            {expanded ? t("showLessButton.label") : t("showMoreButton.label")}
          </Button>
        </Section>
      )}
      {(canResolve || comment.can_delete) && (
        <Section
          flexDirection="row"
          justifyContent="start"
          height="fit"
          gap={1}
        >
          {canResolve && (
            <Button
              size="sm"
              prominence="tertiary"
              icon={resolved ? SvgRefreshCw : SvgCheckCircle}
              disabled={disabled}
              onClick={() => onResolve(!resolved)}
            >
              {resolved ? t("reopenButton.label") : t("resolveButton.label")}
            </Button>
          )}
          {comment.can_delete && (
            <Button
              size="sm"
              prominence="tertiary"
              icon={SvgTrash}
              disabled={disabled}
              onClick={onDelete}
            >
              {t("deleteButton.label")}
            </Button>
          )}
        </Section>
      )}
    </Section>
  );
}

interface PageCommentsProps {
  artifactId: string;
  /** The role of the user who reads the comments. A viewer only reads. */
  role: HostedPageRole;
  /** On a phone the panel lies over the page, which keeps its size. The
   * parent is then the positioned box that the panel fills. */
  overlay: boolean;
  onClose: () => void;
  /** The server refused a write for the role, which is then out of date. */
  onRefused: () => void;
}

/** The comments on a hosted page, newest first, beside the page's frame.
 * Onyx draws them outside the frame, where the page cannot read or change
 * them. */
export default function PageComments({
  artifactId,
  role,
  overlay,
  onClose,
  onRefused,
}: PageCommentsProps) {
  const t = useTranslations("chat.hostedPage.comments");
  const { mutate: mutateCache } = useSWRConfig();
  const [pageNum, setPageNum] = useState(0);
  const { data, error, mutate } = useSWR<
    PaginatedReturnHostedPageCommentView,
    Error
  >(
    SWR_KEYS.hostedPageCommentsPage(artifactId, pageNum, PAGE_SIZE),
    errorHandlingFetcher,
    // The comments of the last page stay while the next one loads.
    { keepPreviousData: true }
  );
  const [draft, setDraft] = useState("");
  const [adding, setAdding] = useState(false);
  const [changing, setChanging] = useState<string | null>(null);
  const [toDelete, setToDelete] = useState<HostedPageCommentView | null>(null);
  const deleteModal = useCreateModal();
  const canWrite = role !== "VIEWER";

  function report(cause: unknown, fallback: string) {
    toast.error(fetchErrorDetail(cause) ?? fallback);
    if (cause instanceof FetchError && cause.status === 403) onRefused();
  }

  // A delete can empty the shown page of the list.
  const pastEnd = !!data && data.items.length === 0 && pageNum > 0;
  useEffect(() => {
    if (pastEnd) setPageNum(0);
  }, [pastEnd]);

  async function add() {
    const content = draft.trim();
    if (!content) return;
    setAdding(true);
    try {
      await addHostedPageComment(artifactId, content);
      setDraft("");
      // The new comment is the first of the first page.
      setPageNum(0);
      await mutateCache(
        SWR_KEYS.hostedPageCommentsPage(artifactId, 0, PAGE_SIZE)
      );
    } catch (cause) {
      report(cause, t("addError"));
    } finally {
      setAdding(false);
    }
  }

  async function change(
    comment: HostedPageCommentView,
    request: Promise<void>,
    fallback: string
  ) {
    setChanging(comment.id);
    try {
      await request;
    } catch (cause) {
      report(cause, fallback);
    }
    // Also after a failure: another user can have changed the comment.
    await mutate();
    setChanging(null);
  }

  const total = data?.total_items ?? 0;
  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  return (
    <Section
      role="complementary"
      aria-label={t("title")}
      data-testid="page-comments"
      className={
        overlay
          ? "absolute inset-0 bg-background-neutral-00"
          : "border-s border-border-01"
      }
      width={overlay ? "full" : PANEL_WIDTH_REM}
      shrink={false}
      justifyContent="start"
      alignItems="stretch"
      gap={0}
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        height="fit"
        shrink={false}
        padding={[2, 4]}
        className="border-b border-border-01"
      >
        <Text as="h2" font="main-ui-action">
          {total > 0 ? t("heading", { count: total }) : t("title")}
        </Text>
        <Button
          icon={SvgX}
          prominence="tertiary"
          tooltip={t("closeButton.label")}
          aria-label={t("closeButton.label")}
          onClick={onClose}
        />
      </Section>
      <Section
        justifyContent="start"
        alignItems="stretch"
        gap={0}
        padding={[0, 4]}
        className="overflow-y-auto"
      >
        {/* Before the data: the data of an earlier page stays after a read
            that failed, and it is not what this page of the list holds. */}
        {error ? (
          <Section height="fit" alignItems="start" gap={2} padding={[4, 0]}>
            <Text as="p" font="secondary-body" color="status-error-05">
              {fetchErrorDetail(error) ?? t("loadError")}
            </Text>
            <Button prominence="secondary" onClick={() => void mutate()}>
              {t("retryButton.label")}
            </Button>
          </Section>
        ) : !data ? (
          <Section height="fit" padding={6}>
            <OnyxLoader />
          </Section>
        ) : total === 0 ? (
          <Section height="fit" padding={[4, 0]}>
            <EmptyMessageCard
              icon={SvgMessageCircle}
              title={canWrite ? t("empty.writerTitle") : t("empty.viewerTitle")}
            />
          </Section>
        ) : (
          <Section
            role="list"
            aria-label={t("title")}
            justifyContent="start"
            alignItems="stretch"
            height="fit"
            gap={0}
          >
            {data.items.map((comment) => (
              <PageComment
                key={comment.id}
                comment={comment}
                canResolve={canWrite}
                disabled={changing !== null}
                onResolve={(resolved) =>
                  void change(
                    comment,
                    setHostedPageCommentResolved(
                      artifactId,
                      comment.id,
                      resolved
                    ),
                    t("changeError")
                  )
                }
                onDelete={() => {
                  setToDelete(comment);
                  deleteModal.toggle(true);
                }}
              />
            ))}
          </Section>
        )}
        {total > PAGE_SIZE && (
          <Section height="fit" shrink={false} padding={[2, 0]}>
            <Pagination
              variant="simple"
              size="sm"
              currentPage={pageNum + 1}
              totalPages={totalPages}
              onChange={(page) => setPageNum(page - 1)}
            />
          </Section>
        )}
      </Section>
      {canWrite && (
        <Section
          alignItems="stretch"
          height="fit"
          shrink={false}
          gap={2}
          padding={4}
          className="border-t border-border-01"
        >
          <InputTextArea
            aria-label={t("input.label")}
            placeholder={t("input.placeholder")}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            maxLength={HOSTED_PAGE_COMMENT_MAX_CHARS}
            autoResize
            rows={2}
            maxRows={8}
          />
          <Section flexDirection="row" justifyContent="between" height="fit">
            <CharacterCount
              value={draft}
              limit={HOSTED_PAGE_COMMENT_MAX_CHARS}
            />
            <Button
              disabled={adding || draft.trim() === ""}
              onClick={() => void add()}
            >
              {t("addButton.label")}
            </Button>
          </Section>
        </Section>
      )}
      <deleteModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("deleteModal.title")}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              onClick={() => {
                deleteModal.toggle(false);
                if (toDelete)
                  void change(
                    toDelete,
                    deleteHostedPageComment(artifactId, toDelete.id),
                    t("deleteError")
                  );
              }}
            >
              {t("deleteButton.label")}
            </Button>
          }
        >
          {t("deleteModal.description")}
        </ConfirmationModalLayout>
      </deleteModal.Provider>
    </Section>
  );
}
