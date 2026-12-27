"use client";

import { useState } from "react";
import { SvgBrain } from "@opal/icons";
import { Button, Text, useCreateModal } from "@opal/components";
import { Section } from "@opal/layouts";
import { useTranslations } from "next-intl";
import FileTile from "@/refresh-components/tiles/FileTile";
import MemoriesModal, {
  sortMemoryFiles,
} from "@/refresh-components/modals/MemoriesModal";
import type { MemoryFile } from "@/lib/types";
import { useSettings } from "@/lib/settings/hooks";

interface MemoriesProps {
  memories: MemoryFile[];
}

/** The first entry of a memory file, for a tile's preview. */
function firstEntry(content: string): string {
  const line = content
    .split("\n")
    .map((text) => text.trim())
    .find((text) => text.length > 0 && !text.startsWith("#"));
  return (line ?? "").replace(/^[-*]\s+/, "");
}

/** The user's memory files, read-only. A user changes memory by chatting. */
export default function Memories({ memories }: MemoriesProps) {
  const t = useTranslations("settings.memory");
  const { appName } = useSettings();
  const memoriesModal = useCreateModal();
  const [targetPath, setTargetPath] = useState<string | undefined>();
  const files = sortMemoryFiles(memories);

  return (
    <>
      {files.length === 0 ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("empty.description", { appName })}
        </Text>
      ) : (
        // Wraps on a phone: the tiles stack, and View All goes below them.
        <Section
          flexDirection="row"
          alignItems="center"
          justifyContent="between"
          gap={0.5}
          height="auto"
          wrap
        >
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0.5}
            width="fit"
            height="auto"
            wrap
          >
            {files.slice(0, 2).map((file) => (
              <FileTile
                key={file.path}
                title={file.path}
                description={firstEntry(file.content)}
                onOpen={() => {
                  setTargetPath(file.path);
                  memoriesModal.toggle(true);
                }}
              />
            ))}
          </Section>
          <Button
            prominence="secondary"
            icon={SvgBrain}
            onClick={() => {
              setTargetPath(undefined);
              memoriesModal.toggle(true);
            }}
          >
            {t("viewAll.label", { count: files.length })}
          </Button>
        </Section>
      )}

      <memoriesModal.Provider>
        <MemoriesModal initialPath={targetPath} />
      </memoriesModal.Provider>
    </>
  );
}
