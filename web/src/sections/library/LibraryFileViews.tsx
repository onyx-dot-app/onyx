"use client";

import { useTranslations } from "next-intl";
import { CopyButton, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { getFileIcon } from "@/lib/utils";
import { CodeFilePreview } from "@/sections/file-preview/CodeFilePreview";
import { Paper, ScrollCanvas } from "@/sections/library/LibraryFileCanvas";

interface PlainTextProps {
  text: string;
}

export function PlainText({ text }: PlainTextProps) {
  return (
    <div className="whitespace-pre-wrap [overflow-wrap:anywhere]">
      <Text as="p" font="main-content-body" color="text-04">
        {text}
      </Text>
    </div>
  );
}

interface CodePaperProps {
  fileName: string;
  text: string;
  language: string;
}

export function CodePaper({ fileName, text, language }: CodePaperProps) {
  const t = useTranslations("library.file.view");
  const Icon = getFileIcon(fileName);
  return (
    <ScrollCanvas>
      <Paper wide>
        <Section
          flexDirection="row"
          justifyContent="between"
          gap={2}
          height="auto"
          padding={2}
          className="border-b border-border-01"
        >
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={2}
            width="fit"
            height="auto"
            className="ms-2 min-w-0"
          >
            <Icon size={16} className="shrink-0 text-text-03" />
            <Text font="secondary-body" color="text-03" maxLines={1}>
              {fileName}
            </Text>
          </Section>
          <CopyButton
            size="md"
            tooltip={t("copy")}
            aria-label={t("copy")}
            getCopyText={() => text}
          />
        </Section>
        <CodeFilePreview text={text} language={language} variant="page" />
      </Paper>
    </ScrollCanvas>
  );
}
