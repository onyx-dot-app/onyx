"use client";

import { useState } from "react";
import { Button, InputMultiUpload } from "@opal/components";
import { SvgArrowRight } from "@opal/icons";
import { InputVertical, Section } from "@opal/layouts";
import { useTranslations } from "next-intl";
import useCCPairs from "@/hooks/useCCPairs";
import { submitFiles } from "@/lib/connectors/svc";
import { refreshPlaygroundCaps } from "@/lib/playground/hooks";
import QuestionHead from "@/sections/playground-onboarding/QuestionHead";

interface UploadStepProps {
  description: string;
  disabled: boolean;
  onUploaded: () => void;
}

/** Uploads files as the first source, without leaving onboarding. */
export default function UploadStep({
  description,
  disabled,
  onUploaded,
}: UploadStepProps) {
  const t = useTranslations("onboarding.playground.source.upload");
  const { refetch } = useCCPairs();
  const [files, setFiles] = useState<File[]>([]);
  const [uploading, setUploading] = useState(false);

  async function startIndexing(): Promise<void> {
    setUploading(true);
    // submitFiles shows its own error toast and returns null on a failure.
    const created = await submitFiles(files, t("connectorName"), "public");
    if (created) {
      void refreshPlaygroundCaps();
      await refetch();
      onUploaded();
    }
    setUploading(false);
  }

  const busy = disabled || uploading;
  return (
    <>
      <QuestionHead title={t("title")} description={description} />
      <InputVertical title={t("files.label")} withLabel="onboarding-files">
        <InputMultiUpload
          id="onboarding-files"
          value={files}
          onFilesChange={setFiles}
          variant={busy ? "disabled" : "primary"}
          data-testid="onboarding-upload"
        />
      </InputVertical>
      <Section flexDirection="row" justifyContent="end" height="fit">
        <Button
          rightIcon={SvgArrowRight}
          disabled={busy || files.length === 0}
          onClick={() => void startIndexing()}
        >
          {t("start.label")}
        </Button>
      </Section>
    </>
  );
}
