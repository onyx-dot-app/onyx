"use client";

import { useLayoutEffect, useState, type ReactNode } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { Button, Dropdown, OnyxLoader, Text } from "@opal/components";
import {
  SvgBubbleText,
  SvgHome,
  SvgLink,
  SvgMoreHorizontal,
  SvgStopCircle,
} from "@opal/icons";
import { ContentAction, Section, toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { copyText } from "@opal/utils";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  isNotFoundError,
} from "@/lib/fetcher";
import { getFileIcon } from "@/lib/utils";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import {
  useRecordHostedPageOpen,
  useSetChatArtifactHosted,
} from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import { routeWithQuery } from "@/lib/routes";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ArtifactUnavailable } from "@/sections/chat/ArtifactLinkPage";
import { WidgetCard } from "@/sections/chat/WidgetCard";
import { FilePreviewScope } from "@/sections/file-preview/FilePreview";

// A revalidation would load a page that is in use again, and lose its state.
const HOSTED_PAGE_SWR_OPTIONS = {
  revalidateOnFocus: false,
  revalidateOnReconnect: false,
  shouldRetryOnError: false,
};

interface HostedPageBarProps {
  children?: ReactNode;
}

/** The bar above a hosted page. Onyx draws it outside the frame, where the
 * page cannot change it. */
function HostedPageBar({ children }: HostedPageBarProps) {
  const t = useTranslations("chat.hostedPage");
  const navigation = useNavigation();
  return (
    <Section
      data-testid="hosted-page-bar"
      className="border-b border-border-01"
      flexDirection="row"
      justifyContent="start"
      height="fit"
      shrink={false}
      gap={0.5}
      padding={[1, 2]}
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
  );
}

interface HostedPageProps {
  artifactId: string;
}

interface HostedPageContentProps extends HostedPageProps {
  setHosted: ReturnType<typeof useSetChatArtifactHosted>;
  appName: string;
}

function HostedPageContent({
  artifactId,
  appName,
  setHosted,
}: HostedPageContentProps) {
  const t = useTranslations("chat.hostedPage");
  const navigation = useNavigation();
  const { data: page, error } = useSWR<HostedPageView, Error>(
    SWR_KEYS.hostedPage(artifactId),
    errorHandlingFetcher,
    HOSTED_PAGE_SWR_OPTIONS
  );
  const [stopping, setStopping] = useState(false);
  const [stopped, setStopped] = useState(false);
  const name = page && !stopped ? publishedFileLabel(page) : null;
  useRecordHostedPageOpen(name === null ? null : artifactId);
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
  const stop = async () => {
    setStopping(true);
    try {
      await setHosted(artifactId, false);
      setStopped(true);
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("stopButton.error"));
      setStopping(false);
    }
  };
  return (
    <>
      <HostedPageBar>
        <ContentAction
          font="main-ui-action"
          icon={getFileIcon(page.name)}
          title={name}
          titleMaxLines={1}
          headingLevel={1}
          padding={2}
          rightChildren={
            <Section flexDirection="row" width="fit" gap={2}>
              <Text font="secondary-body" color="text-03">
                {t("version.label", { version: page.version })}
              </Text>
              {/* Only the page's owner gets the chat's id. */}
              {page.chat_id !== null && (
                <Button
                  {...navigation.linkTo(
                    routeWithQuery("/app", {
                      [SEARCH_PARAM_NAMES.CHAT_ID]: page.chat_id,
                      [SEARCH_PARAM_NAMES.ARTIFACT_ID]: artifactId,
                    })
                  )}
                  icon={SvgBubbleText}
                  prominence="secondary"
                >
                  {t("openChatButton.label")}
                </Button>
              )}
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
                  items={[
                    {
                      kind: "action",
                      id: "copy-link",
                      title: t("copyLinkItem.title"),
                      icon: SvgLink,
                      onSelect: () => void copyLink(),
                    },
                    // Only the owner can stop the hosting.
                    ...(page.role === "OWNER"
                      ? [
                          {
                            kind: "action" as const,
                            id: "stop-hosting",
                            title: t("stopButton.label"),
                            icon: SvgStopCircle,
                            danger: true,
                            onSelect: () => void stop(),
                          },
                        ]
                      : []),
                  ]}
                />
              </Dropdown>
            </Section>
          }
        />
      </HostedPageBar>
      <WidgetCard page title={name} code={page.html} state="complete" />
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
  return (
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
        />
      </Section>
    </FilePreviewScope>
  );
}
