"use client";

import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import useSWR, { useSWRConfig } from "swr";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import type { HostedPageView } from "@onyx-ai/shared/api";
import {
  Button,
  Dropdown,
  MessageCard,
  OnyxLoader,
  Text,
  useCreateModal,
  type DropdownMenuRow,
} from "@opal/components";
import {
  SvgBubbleText,
  SvgCopy,
  SvgDownload,
  SvgEdit,
  SvgHistory,
  SvgHome,
  SvgLink,
  SvgMessageCircle,
  SvgMoreHorizontal,
  SvgPin,
  SvgPinned,
  SvgRefreshCw,
  SvgShare,
  SvgTrash,
  SvgUsers,
} from "@opal/icons";
import {
  ConfirmationModalLayout,
  Content,
  Section,
  toast,
} from "@opal/layouts";
import { useScreenSize } from "@opal/hooks";
import { useNavigation } from "@opal/navigation";
import { timeAgo } from "@opal/time";
import { copyText } from "@opal/utils";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { downloadFile } from "@/lib/download";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  isNotFoundError,
} from "@/lib/fetcher";
import { getFileIcon } from "@/lib/utils";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { earlierVersionPageData } from "@/lib/hostedPages/data";
import {
  useHostedPageRoleLabel,
  usePageData,
  useRecordHostedPageOpen,
  useSetChatArtifactHosted,
  useSetHostedPagePinned,
} from "@/lib/hostedPages/hooks";
import {
  duplicateHostedPage,
  hostedPagePath,
  restoreHostedPageVersion,
} from "@/lib/hostedPages/svc";
import { routeWithQuery } from "@/lib/routes";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ArtifactUnavailable } from "@/sections/chat/ArtifactLinkPage";
import { PageDataContext, WidgetCard } from "@/sections/chat/WidgetCard";
import { FilePreviewScope } from "@/sections/file-preview/FilePreview";
import EditPageDetailsModal from "@/sections/hosted-pages/EditPageDetailsModal";
import PageComments from "@/sections/hosted-pages/PageComments";
import PageRequestsReviewModal from "@/sections/hosted-pages/PageRequestsReviewModal";
import PageVersionsModal from "@/sections/hosted-pages/PageVersionsModal";
import SharePageModal from "@/sections/hosted-pages/SharePageModal";

// A read on focus brings a role that the owner changed. The frame loads again
// only for a newer version, so the same page keeps its state.
const HOSTED_PAGE_SWR_OPTIONS = {
  revalidateOnReconnect: false,
  shouldRetryOnError: false,
};

interface HostedPageBarProps {
  /** The page's name and its menu, after the way home. */
  children?: ReactNode;
  /** The row under the name: when the page changed last and what its reader can do. */
  status?: ReactNode;
}

/** The bar above a hosted page. Onyx draws it outside the frame, where the
 * page cannot change it. */
function HostedPageBar({ children, status }: HostedPageBarProps) {
  const t = useTranslations("chat.hostedPage");
  const navigation = useNavigation();
  return (
    <Section
      data-testid="hosted-page-bar"
      alignItems="stretch"
      height="fit"
      shrink={false}
      gap={0}
    >
      <Section
        className="border-b border-border-01 bg-background-tint-01"
        flexDirection="row"
        justifyContent="start"
        gap={0.5}
        padding={[0.5, 2]}
      >
        <Button
          {...navigation.linkTo("/app")}
          icon={SvgHome}
          prominence="tertiary"
          tooltip={t("homeButton.tooltip")}
          aria-label={t("homeButton.tooltip")}
        />
        {children}
      </Section>
      {status}
    </Section>
  );
}

interface HostedPageProps {
  artifactId: string;
}

interface SharedPage {
  page: HostedPageView;
  onSaved: () => void;
}

interface EditedPage {
  title: string;
  onSaved: (title: string) => void;
  /** Counts the opens, so each one starts from the page's title. */
  opened: number;
}

interface HostedPageContentProps extends HostedPageProps {
  setHosted: ReturnType<typeof useSetChatArtifactHosted>;
  setPinned: ReturnType<typeof useSetHostedPagePinned>;
  appName: string;
  /** Opens the share dialog of the page, for its owner. `onSaved` runs after
   * each change of a share. */
  onShare: (page: HostedPageView, onSaved: () => void) => void;
  /** Opens the details dialog of the page, for its owner. `onSaved` runs
   * with the title that the server took. */
  onEditDetails: (
    page: HostedPageView,
    onSaved: (title: string) => void
  ) => void;
  /** Opens the review of the page's data requests, for an owner whose login
   * they do not run on yet. `onTurnedOn` runs after the owner turns them on. */
  onReview: (onTurnedOn: () => void) => void;
}

function HostedPageContent({
  artifactId,
  appName,
  setHosted,
  setPinned,
  onShare,
  onEditDetails,
  onReview,
}: HostedPageContentProps) {
  const t = useTranslations("chat.hostedPage");
  const navigation = useNavigation();
  const {
    data: page,
    error,
    mutate,
  } = useSWR<HostedPageView, Error>(
    SWR_KEYS.hostedPage(artifactId),
    errorHandlingFetcher,
    HOSTED_PAGE_SWR_OPTIONS
  );
  const [stopping, setStopping] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [duplicating, setDuplicating] = useState(false);
  // Counts the loads of the same version in a new frame: a refresh, and a
  // turn-on of the data requests.
  const [run, setRun] = useState(0);
  const locale = useLocale();
  const format = useFormatter();
  const [commentsOpen, setCommentsOpen] = useState(false);
  const roleLabel = useHostedPageRoleLabel();
  const { isMobile } = useScreenSize();
  const stopModal = useCreateModal();
  const versionsModal = useCreateModal();
  const { mutate: mutateCache } = useSWRConfig();
  const [restoring, setRestoring] = useState(false);
  // The earlier version that the owner picked. Null: the current one.
  const [pickedVersion, setPickedVersion] = useState<number | null>(null);
  const { data: picked } = useSWR<HostedPageView, Error>(
    pickedVersion === null
      ? null
      : SWR_KEYS.hostedPageVersion(artifactId, pickedVersion),
    errorHandlingFetcher,
    {
      ...HOSTED_PAGE_SWR_OPTIONS,
      // A version never changes, and its body can be megabytes.
      revalidateOnFocus: false,
      onError: () => {
        setPickedVersion(null);
        toast.error(t("versionHistory.loadError"));
      },
    }
  );
  // The frame shows the current version until the picked one is here, and
  // again when the page gets another owner.
  const earlier =
    page?.role === "OWNER" &&
    pickedVersion !== null &&
    picked?.version === pickedVersion
      ? picked
      : null;
  const name = page && !stopped ? publishedFileLabel(page) : null;
  useRecordHostedPageOpen(name === null ? null : artifactId);
  // A data request of an older version gets no result: the frame loads the
  // newest version in its place.
  const loadNewest = useCallback(() => void mutate(), [mutate]);
  // An earlier version runs no data request, as a frame with no version,
  // and changes no saved data.
  const currentData = usePageData(
    artifactId,
    earlier === null ? (page?.version ?? null) : null,
    loadNewest
  );
  const pageData = useMemo(
    () =>
      earlier !== null && currentData !== null
        ? earlierVersionPageData(currentData)
        : currentData,
    [earlier, currentData]
  );
  // The tab reads as a chat's tab does: the page's name, then the app's.
  useLayoutEffect(() => {
    document.title = name ? `${name} | ${appName}` : appName;
  }, [name, appName]);

  if (error || stopped) {
    // The server gives one 404 for a page that is not hosted and for another
    // user's, so the link cannot probe. Its other refusals say why.
    const reason =
      stopped || isNotFoundError(error) ? null : fetchErrorDetail(error);
    return (
      <>
        <HostedPageBar />
        <ArtifactUnavailable
          title={t("unavailable.title")}
          description={reason ?? t("unavailable.description")}
        />
      </>
    );
  }
  if (!page || name === null)
    return (
      <>
        <HostedPageBar />
        {/* Where the page's own loader shows next */}
        <Section>
          <OnyxLoader />
        </Section>
      </>
    );

  const copyLink = async () => {
    try {
      await copyText(`${window.location.origin}${hostedPagePath(artifactId)}`);
      toast.success(t("copyLinkItem.copied"));
    } catch {
      toast.error(t("copyLinkItem.error"));
    }
  };
  // The page's own copy and the sidebar's list both show the change at once.
  const togglePin = async () => {
    const pinned = !page.pinned;
    const showPinned = (shown: boolean) =>
      void mutate((current) => current && { ...current, pinned: shown }, {
        revalidate: false,
      });
    showPinned(pinned);
    try {
      await setPinned(page, pinned);
    } catch {
      showPinned(!pinned);
      toast.error(pinned ? t("pinItem.error") : t("unpinItem.error"));
    }
  };
  const duplicate = async () => {
    if (duplicating) return;
    setDuplicating(true);
    try {
      navigation.go(hostedPagePath(await duplicateHostedPage(artifactId)));
    } catch {
      toast.error(t("duplicateItem.error"));
    } finally {
      setDuplicating(false);
    }
  };
  const restore = async (version: number) => {
    setRestoring(true);
    try {
      await restoreHostedPageVersion(artifactId, version, page.version);
      versionsModal.toggle(false);
      setPickedVersion(null);
    } catch {
      toast.error(t("versionHistory.restoreButton.error"));
    } finally {
      setRestoring(false);
    }
    // Also after a refusal: the page can have a newer version.
    void mutateCache(SWR_KEYS.hostedPageVersions(artifactId), undefined, {
      revalidate: true,
    });
    void mutate();
  };
  const stop = async () => {
    setStopping(true);
    try {
      await setHosted(artifactId, false);
      setStopped(true);
      navigation.go("/app");
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("stopButton.error"));
      setStopping(false);
    }
  };
  // The owner alone shares the page, stops its hosting and has its chat and
  // its earlier versions. A share of a page is no share of its chat, and it
  // opens the page as it is now.
  const isOwner = page.role === "OWNER";
  const shown = earlier ?? page;
  const chatId: string | null = isOwner ? page.chat_id : null;
  // An editor changes the page in a chat of their own: the page's file is
  // in its owner's chat, which a share does not open.
  const editHref =
    page.role === "EDITOR"
      ? routeWithQuery("/app", {
          // Only the ID: the page's name is text that another user chose,
          // and the message goes out as the editor's own.
          [SEARCH_PARAM_NAMES.USER_PROMPT]: t("editButton.prompt", {
            id: artifactId,
          }),
        })
      : null;
  const menuTitle = t("updatedOn.label", {
    date: format.dateTime(new Date(page.updated_at), {
      month: "short",
      day: "numeric",
    }),
  });
  const readerLine = isOwner
    ? null
    : t("sharedBy.label", {
        owner: page.owner_email,
        role: roleLabel(page.role),
      });
  const commentsLabel = t("comments.title");
  const shareLabel = page.has_shares
    ? t("shareButton.sharedLabel")
    : t("shareButton.label");
  const options: DropdownMenuRow[] = [];
  if (chatId !== null)
    options.push({
      kind: "action",
      id: "open-chat",
      title: t("openChatButton.label"),
      icon: SvgBubbleText,
      ...navigation.linkTo(
        routeWithQuery("/app", {
          [SEARCH_PARAM_NAMES.CHAT_ID]: chatId,
          [SEARCH_PARAM_NAMES.ARTIFACT_ID]: artifactId,
        })
      ),
    });
  if (editHref !== null)
    options.push({
      kind: "action",
      id: "edit",
      title: t("editButton.label"),
      icon: SvgEdit,
      ...navigation.linkTo(editHref),
    });
  options.push({
    kind: "action",
    id: "pin",
    title: page.pinned ? t("unpinItem.title") : t("pinItem.title"),
    icon: page.pinned ? SvgPinned : SvgPin,
    onSelect: () => void togglePin(),
  });
  if (isOwner)
    options.push({
      kind: "action",
      id: "edit-details",
      title: t("editDetailsItem.title"),
      icon: SvgEdit,
      onSelect: () =>
        onEditDetails(
          page,
          (title) =>
            void mutate((current) => current && { ...current, title }, {
              revalidate: false,
            })
        ),
    });
  options.push({
    kind: "action",
    id: "duplicate",
    title: t("duplicateItem.title"),
    icon: SvgCopy,
    disabled: duplicating,
    onSelect: () => void duplicate(),
  });
  options.push({
    kind: "action",
    id: "copy-link",
    title: t("copyLinkItem.title"),
    icon: SvgLink,
    onSelect: () => void copyLink(),
  });
  if (isOwner)
    options.push({
      kind: "action",
      id: "version-history",
      title: t("versionHistory.title"),
      icon: SvgHistory,
      onSelect: () => versionsModal.toggle(true),
    });
  options.push({
    kind: "action",
    id: "export",
    title: t("exportItem.title"),
    icon: SvgDownload,
    onSelect: () =>
      downloadFile(page.name, { content: shown.html, mimeType: "text/html" }),
  });
  const ownerOptions: DropdownMenuRow[] = isOwner
    ? [
        {
          kind: "action",
          id: "stop-hosting",
          title: t("stopButton.label"),
          icon: SvgTrash,
          danger: true,
          onSelect: () => stopModal.toggle(true),
        },
      ]
    : [];
  return (
    <>
      <HostedPageBar
        status={
          earlier !== null ? (
            <Section
              className="bg-background-tint-00"
              flexDirection="row"
              justifyContent="between"
              gap={2}
              padding={[1, 2, 0, 4]}
            >
              <Text as="p" font="secondary-body" color="text-03">
                {t("versionHistory.version", { number: earlier.version })}
              </Text>
              <Section flexDirection="row" width="fit" gap={0.5}>
                <Button
                  prominence="tertiary"
                  disabled={restoring}
                  onClick={() => void restore(earlier.version)}
                >
                  {t("versionHistory.restoreButton.label")}
                </Button>
                <Button
                  prominence="secondary"
                  onClick={() => setPickedVersion(null)}
                >
                  {t("versionHistory.backButton.label")}
                </Button>
              </Section>
            </Section>
          ) : (
            <Section
              className="bg-background-tint-00"
              flexDirection="row"
              justifyContent="between"
              gap={2}
              padding={[1, 2, 0, 2]}
            >
              <Section
                flexDirection="row"
                justifyContent="start"
                width="fit"
                gap={1}
              >
                <Button
                  icon={SvgRefreshCw}
                  prominence="tertiary"
                  tooltip={t("refreshButton.tooltip")}
                  aria-label={t("refreshButton.tooltip")}
                  onClick={() =>
                    void mutate().then(() => setRun((count) => count + 1))
                  }
                />
                <Text font="secondary-body" color="text-03">
                  {t("updated.label", {
                    time: timeAgo(page.updated_at, locale) ?? "",
                  })}
                </Text>
                {readerLine !== null && (
                  <Text font="secondary-body" color="text-03" maxLines={1}>
                    {readerLine}
                  </Text>
                )}
              </Section>
              <Section flexDirection="row" width="fit" gap={0.5}>
                <Button
                  icon={SvgMessageCircle}
                  prominence="tertiary"
                  interaction={commentsOpen ? "hover" : "rest"}
                  tooltip={commentsLabel}
                  aria-label={commentsLabel}
                  aria-expanded={commentsOpen}
                  onClick={() => setCommentsOpen((open) => !open)}
                />
                {isOwner && (
                  <Button
                    icon={page.has_shares ? SvgUsers : SvgShare}
                    prominence="tertiary"
                    // The same HTML does not load the frame again, so the page
                    // keeps its state.
                    onClick={() => onShare(page, () => void mutate())}
                  >
                    {shareLabel}
                  </Button>
                )}
              </Section>
            </Section>
          )
        }
      >
        <Content
          font="main-ui-action"
          icon={getFileIcon(page.name)}
          title={name}
          titleMaxLines={1}
          headingLevel={1}
          width="fit"
        />
        <Dropdown>
          <Dropdown.Trigger asChild>
            <Button
              icon={SvgMoreHorizontal}
              prominence="tertiary"
              disabled={stopping}
              tooltip={t("optionsMenu.label")}
              aria-label={t("optionsMenu.label")}
            />
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("optionsMenu.label")}
            maxHeight="none"
            items={[
              { kind: "group", title: menuTitle, items: options },
              // An empty group would still draw its line.
              ...(isOwner
                ? [{ kind: "group" as const, items: ownerOptions }]
                : []),
            ]}
          />
        </Dropdown>
      </HostedPageBar>
      {page.requests_wait_for_owner && earlier === null && (
        <Section height="fit" shrink={false} padding={[1, 2]}>
          <MessageCard
            variant="warning"
            role="status"
            title={t("ownerNotice.title")}
            description={t("ownerNotice.description")}
            rightChildren={
              <Button
                prominence="secondary"
                onClick={() =>
                  onReview(() => {
                    // The page reads its data again, in a new frame.
                    setRun((count) => count + 1);
                    void mutate();
                  })
                }
              >
                {t("ownerNotice.reviewButton.label")}
              </Button>
            }
          />
        </Section>
      )}
      {/* The frame keeps its place in the row, so the panel does not load
          the page again. */}
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="stretch"
        gap={0}
        className="relative"
      >
        <PageDataContext.Provider value={pageData}>
          <WidgetCard
            // A frame keeps the code that it started with.
            key={`${shown.version}:${run}`}
            page
            title={name}
            code={shown.html}
            state="complete"
          />
        </PageDataContext.Provider>
        {commentsOpen && earlier === null && (
          <PageComments
            artifactId={artifactId}
            role={page.role}
            overlay={isMobile}
            onClose={() => setCommentsOpen(false)}
            onRefused={() => void mutate()}
          />
        )}
      </Section>
      <stopModal.Provider>
        <ConfirmationModalLayout
          icon={SvgTrash}
          title={t("stopModal.title")}
          onClose={() => stopModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              onClick={() => {
                stopModal.toggle(false);
                void stop();
              }}
            >
              {t("stopButton.label")}
            </Button>
          }
        >
          {t("stopModal.description")}
        </ConfirmationModalLayout>
      </stopModal.Provider>
      {isOwner && (
        <versionsModal.Provider>
          <PageVersionsModal
            artifactId={artifactId}
            name={name}
            restoring={restoring}
            onView={(version) => {
              versionsModal.toggle(false);
              setPickedVersion(version.current ? null : version.version);
            }}
            onRestore={(version) => void restore(version)}
          />
        </versionsModal.Provider>
      )}
    </>
  );
}

/** A hosted page at its link: the newest version of its owner's HTML chat
 * file, with its scripts on, in the isolated frame of a chat visual. Its own
 * SWR cache goes with the view, so each visit loads the page again. */
export default function HostedPage({ artifactId }: HostedPageProps) {
  // Both use the app's cache: the page's own starts empty on each visit, and
  // the chat panel reads the hosted state from the app's.
  const { appName } = useSettings();
  const setHosted = useSetChatArtifactHosted();
  const setPinned = useSetHostedPagePinned();
  // The dialog is outside the page's cache too: it reads the app's users
  // and groups. The page stays set on close so the dialog stays mounted
  // while it animates out.
  const shareModal = useCreateModal();
  const [shared, setShared] = useState<SharedPage | null>(null);
  const detailsModal = useCreateModal();
  const [edited, setEdited] = useState<EditedPage | null>(null);
  const reviewModal = useCreateModal();
  // Null until the owner opens the review.
  const [onTurnedOn, setOnTurnedOn] = useState<(() => void) | null>(null);
  return (
    <>
      <FilePreviewScope>
        <Section
          gap={0}
          justifyContent="start"
          alignItems="stretch"
          height="full"
        >
          <HostedPageContent
            artifactId={artifactId}
            appName={appName}
            setHosted={setHosted}
            setPinned={setPinned}
            onShare={(page, onSaved) => {
              setShared({ page, onSaved });
              shareModal.toggle(true);
            }}
            onEditDetails={(page, onSaved) => {
              setEdited((last) => ({
                title: publishedFileLabel(page),
                onSaved,
                opened: (last?.opened ?? 0) + 1,
              }));
              detailsModal.toggle(true);
            }}
            onReview={(turnedOn) => {
              setOnTurnedOn(() => turnedOn);
              reviewModal.toggle(true);
            }}
          />
        </Section>
      </FilePreviewScope>
      <shareModal.Provider>
        {shared && (
          <SharePageModal
            artifactId={artifactId}
            name={publishedFileLabel(shared.page)}
            ownerEmail={shared.page.owner_email}
            onSaved={shared.onSaved}
          />
        )}
      </shareModal.Provider>
      <detailsModal.Provider>
        {edited && (
          <EditPageDetailsModal
            key={edited.opened}
            artifactId={artifactId}
            title={edited.title}
            onSaved={edited.onSaved}
          />
        )}
      </detailsModal.Provider>
      <reviewModal.Provider>
        {onTurnedOn && (
          <PageRequestsReviewModal
            artifactId={artifactId}
            onTurnedOn={onTurnedOn}
          />
        )}
      </reviewModal.Provider>
    </>
  );
}
