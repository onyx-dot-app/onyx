"use client";

import { useState } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import type { HostedPageView } from "@onyx-ai/shared/api";
import { Button } from "@opal/components";
import {
  ContentAction,
  IllustrationContent,
  Section,
  toast,
} from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import SvgNoResult from "@opal/illustrations/no-result";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { getFileIcon } from "@/lib/utils";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { setChatArtifactHosted } from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import { WidgetCard } from "@/sections/chat/WidgetCard";
import { FilePreviewScope } from "@/sections/file-preview/FilePreview";

// The page loads once per visit. A new version shows on the next visit.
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

  // The same for a page that is not hosted and one of another user, so the
  // link cannot probe for files.
  if (error || stopped)
    return (
      <Section height="full">
        <IllustrationContent
          illustration={SvgNoResult}
          title={t("unavailable.title")}
          description={t("unavailable.description")}
        />
      </Section>
    );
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
      <WidgetCard
        key={page.version}
        page
        title={name}
        code={page.html}
        state="complete"
      />
    </Section>
  );
}

/** A hosted page at its link: the newest version of its owner's HTML chat
 * file, with its scripts on, in the isolated frame of a chat visual. Each
 * visit loads the page again: no cache of the app keeps it. */
export default function HostedPage({ artifactId }: HostedPageProps) {
  return (
    <FilePreviewScope>
      <HostedPageContent artifactId={artifactId} />
    </FilePreviewScope>
  );
}
