"use client";

import { useState } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { Button } from "@opal/components";
import { ContentAction, Section, toast } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import {
  errorHandlingFetcher,
  fetchErrorDetail,
  isNotFoundError,
} from "@/lib/fetcher";
import { getFileIcon } from "@/lib/utils";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { setChatArtifactHosted } from "@/lib/hostedPages/svc";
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

interface HostedPageProps {
  artifactId: string;
}

function HostedPageContent({ artifactId }: HostedPageProps) {
  const t = useTranslations("chat.hostedPage");
  const { data: page, error } = useSWR<HostedPageView, Error>(
    SWR_KEYS.hostedPage(artifactId),
    errorHandlingFetcher,
    HOSTED_PAGE_SWR_OPTIONS
  );
  const [stopping, setStopping] = useState(false);
  const [stopped, setStopped] = useState(false);

  if (error || stopped) {
    // The server gives one 404 for a page that is not hosted and for another
    // user's, so the link cannot probe. Its other refusals say why.
    const reason =
      stopped || isNotFoundError(error) ? null : fetchErrorDetail(error);
    return (
      <ArtifactUnavailable
        title={t("unavailable.title")}
        description={reason ?? t("unavailable.description")}
      />
    );
  }
  if (!page) return <PageLoader />;

  const name = publishedFileLabel(page);
  const stop = async () => {
    setStopping(true);
    try {
      await setChatArtifactHosted(artifactId, false);
      setStopped(true);
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("stopButton.error"));
      setStopping(false);
    }
  };
  return (
    <Section gap={0} justifyContent="start" alignItems="stretch" height="full">
      {/* The name sits outside the frame, where the page cannot change it. */}
      <div data-testid="hosted-page-header">
        <ContentAction
          font="main-content-emphasis"
          icon={getFileIcon(page.name)}
          title={name}
          padding={2}
          rightChildren={
            <Button
              prominence="secondary"
              disabled={stopping}
              onClick={() => void stop()}
            >
              {t("stopButton.label")}
            </Button>
          }
        />
      </div>
      <WidgetCard page title={name} code={page.html} state="complete" />
    </Section>
  );
}

/** A hosted page at its link: the newest version of its owner's HTML chat
 * file, with its scripts on, in the isolated frame of a chat visual. Its own
 * SWR cache goes with the view, so each visit loads the page again. */
export default function HostedPage({ artifactId }: HostedPageProps) {
  return (
    <FilePreviewScope>
      <HostedPageContent artifactId={artifactId} />
    </FilePreviewScope>
  );
}
