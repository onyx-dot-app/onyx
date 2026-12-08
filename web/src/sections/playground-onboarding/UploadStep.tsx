"use client";

import { useState } from "react";
import { Button, InputMultiUpload } from "@opal/components";
import { SvgArrowRight } from "@opal/icons";
import { InputVertical, Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";
import { useTranslations } from "next-intl";
import QuestionHead from "@/sections/playground-onboarding/QuestionHead";

interface UploadStepProps {
  description: string | RichStr;
  /** The files are being sent. */
  busy: boolean;
  onStart: (files: File[]) => void;
}

/** Picks the files for the first source, without leaving onboarding. */
export default function UploadStep({
  description,
  busy,
  onStart,
}: UploadStepProps) {
  const t = useTranslations("onboarding.playground.source.upload");
  const [files, setFiles] = useState<File[]>([]);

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
          onClick={() => onStart(files)}
        >
          {t("start.label")}
        </Button>
      </Section>
    </>
  );
}
