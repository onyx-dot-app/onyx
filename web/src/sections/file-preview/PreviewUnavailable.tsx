"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { IllustrationContent, Section } from "@opal/layouts";
import { SvgDownloadCloud } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";

type PreviewUnavailableDownload =
  | { fileUrl: string; onDownload?: never }
  | { fileUrl?: never; onDownload: () => void };

type PreviewUnavailableProps = PreviewUnavailableDownload & {
  fileName: string;
  illustration: IconFunctionComponent;
  title: string | RichStr;
  description: string | RichStr;
  onRetry?: () => void;
  // More ways on, after the download, such as a host's "Ask Onyx"
  action?: ReactNode;
};

/** Stands in for a preview that cannot show: why, and a download. */
export function PreviewUnavailable({
  fileName,
  illustration,
  fileUrl,
  onDownload,
  title,
  description,
  onRetry,
  action,
}: PreviewUnavailableProps) {
  const t = useTranslations("chat.filePreview");
  return (
    // The content centers with auto margins, so a short panel scrolls to its top
    <Section
      padding={6}
      gap={0}
      justifyContent="start"
      className="overflow-auto"
    >
      <Section height="auto" gap={0} className="my-auto max-w-2xl shrink-0">
        <IllustrationContent
          size="lg"
          illustration={illustration}
          title={title}
          description={description}
        />
        <Section height="auto" flexDirection="row" gap={3} wrap>
          {onRetry && (
            <Button prominence="secondary" size="lg" onClick={onRetry}>
              {t("retryButton.label")}
            </Button>
          )}
          <Button
            {...(fileUrl === undefined
              ? { onClick: onDownload }
              : { href: fileUrl, download: fileName })}
            icon={SvgDownloadCloud}
            prominence="primary"
            size="lg"
          >
            {t("downloadButton.label")}
          </Button>
          {action}
        </Section>
      </Section>
    </Section>
  );
}
