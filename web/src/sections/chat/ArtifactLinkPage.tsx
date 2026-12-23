"use client";

import { useEffect, type ComponentProps } from "react";
import { useTranslations } from "next-intl";
import { useNavigation, usePathname } from "@opal/navigation";
import { PageLoader } from "@opal/loaders";
import { ContentAction, Section } from "@opal/layouts";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { getFileIcon } from "@/lib/utils";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import {
  artifactLinkDestination,
  parseArtifactLink,
} from "@/lib/chat/artifactLink";
import { useChatArtifact } from "@/lib/chat/hooks";
import { MissingState } from "@/lib/common/components";
import { DownloadButton } from "@/sections/file-preview/DownloadButton";
import { PublishedFilePreview } from "@/sections/chat/PublishedFileViews";

interface ArtifactLinkPageProps {
  artifactId: string;
  version: number | null;
}

/**
 * Opens an artifact link outside a chat, where `artifactLinkDestination`
 * sends it. A user who may open only that version sees the file alone, with
 * its preview and download. Any other user gets ArtifactUnavailable.
 */
export default function ArtifactLinkPage({
  artifactId,
  version,
}: ArtifactLinkPageProps) {
  const navigation = useNavigation();
  // The page stays mounted under the loader of the next page while that
  // renders, so a late response must not send the user back.
  const shownLink = parseArtifactLink(usePathname() ?? "");
  const onLink =
    shownLink?.artifactId === artifactId && shownLink.version === version;
  const {
    data: file,
    error,
    isValidating,
  } = useChatArtifact(artifactId, version);
  const destination = error
    ? artifactLinkDestination(null, { artifactId, version })
    : file
      ? artifactLinkDestination(file, { artifactId, version })
      : null;
  // A cached response or error of an earlier visit can be stale, and SWR
  // keeps it when the refresh fails.
  const settled = !isValidating && onLink;
  const href =
    settled && destination && "href" in destination ? destination.href : null;
  useEffect(() => {
    if (href) navigation.go(href, { replace: true });
  }, [href, navigation]);
  if (settled && destination?.kind === "unavailable")
    return <ArtifactUnavailable />;
  if (destination?.kind !== "fileOnly" || !file) return <PageLoader />;
  return (
    <Section gap={0} justifyContent="start" alignItems="stretch" height="full">
      <div data-testid="artifact-link-header">
        <ContentAction
          font="main-content-emphasis"
          icon={getFileIcon(file.name)}
          title={publishedFileLabel(file)}
          padding={2}
          rightChildren={
            <DownloadButton
              fileUrl={buildImgUrl(file.file_id)}
              fileName={file.name}
            />
          }
        />
      </div>
      <PublishedFilePreview file={file} />
    </Section>
  );
}

/**
 * The page of an artifact link that opens nothing: the same for a file that
 * is gone and one of another user, so the page cannot probe for files.
 */
export function ArtifactUnavailable({
  action,
}: Pick<ComponentProps<typeof MissingState>, "action">) {
  const t = useTranslations("chat.publishedFiles.unavailable");
  return (
    <MissingState
      title={t("title")}
      description={t("description")}
      action={action}
    />
  );
}
