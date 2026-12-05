"use client";

import { useState } from "react";
import { SvgBrain, SvgEdit } from "@opal/icons";
import { Button, SelectCard, Text, useCreateModal } from "@opal/components";
import { Section } from "@opal/layouts";
import { useTranslations } from "next-intl";
import FileTile from "@/refresh-components/tiles/FileTile";
import ButtonTile from "@/refresh-components/tiles/ButtonTile";
import MemoriesModal, {
  sortMemoryFiles,
  useEditMemoryLink,
} from "@/refresh-components/modals/MemoriesModal";
import type { MemoryFile } from "@/lib/types";
import { useSettings } from "@/lib/settings/hooks";
import { useUser } from "@/providers/UserProvider";

interface MemoriesProps {
  memories: MemoryFile[];
}

/** The first entry of a memory file, for a tile's preview. */
function firstEntry(content: string): string {
  const line = content
    .split("\n")
    .map((text) => text.trim())
    .find((text) => text.length > 0 && !text.startsWith("#"));
  return (line ?? "")
    .replace(/^[-*]\s+/, "")
    .replace(/\s*\[[^\]]*:[^\]]*\]$/, "");
}

/** The user's memory files, read-only. A user changes memory by chatting. */
export default function Memories({ memories }: MemoriesProps) {
  const t = useTranslations("settings.memory");
  const { appName } = useSettings();
  const memoriesModal = useCreateModal();
  const editMemory = useEditMemoryLink();
  const [targetPath, setTargetPath] = useState<string | undefined>();
  const files = sortMemoryFiles(memories);
  const { user } = useUser();
  // Without the memory tool, a chat cannot change memory.
  const canEdit = user?.personalization?.enable_memory_tool ?? true;

  return (
    <>
      {files.length === 0 ? (
        <SelectCard
          border="dashed"
          padding={2}
          rounding={3}
          // The viewer keeps the history, so a deletion can be undone.
          onClick={() => {
            setTargetPath(undefined);
            memoriesModal.toggle(true);
          }}
        >
          <Section flexDirection="row" gap={1} justifyContent="between">
            <Section padding={1} width="full" alignItems="start">
              <Text as="p" font="secondary-body" color="text-03">
                {t("empty.description", { appName })}
              </Text>
            </Section>
            {canEdit && (
              <Button
                prominence="tertiary"
                icon={SvgEdit}
                size="md"
                aria-label={t("editButton.label")}
                tooltip={t("editButton.label")}
                onClick={(event) => {
                  event.stopPropagation();
                  editMemory(null);
                }}
              />
            )}
          </Section>
        </SelectCard>
      ) : (
        <Section
          flexDirection="row"
          alignItems="center"
          justifyContent="between"
          gap={0.5}
          height="auto"
        >
          <Section flexDirection="row" gap={0.5} width="fit" height="auto">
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
          <ButtonTile
            title={t("viewAll.title")}
            description={t("viewAll.description", { count: files.length })}
            icon={SvgBrain}
            onClick={() => {
              setTargetPath(undefined);
              memoriesModal.toggle(true);
            }}
          />
        </Section>
      )}

      <memoriesModal.Provider>
        <MemoriesModal initialPath={targetPath} />
      </memoriesModal.Provider>
    </>
  );
}
