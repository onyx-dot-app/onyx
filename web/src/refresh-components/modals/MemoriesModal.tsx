"use client";

import { useEffect, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  CompactMarkdown,
  LineItemButton,
  Modal,
  Text,
  useModalClose,
} from "@opal/components";
import { SvgBrain, SvgEdit, SvgFileText, SvgHistory } from "@opal/icons";
import { SvgEmpty } from "@opal/illustrations";
import { IllustrationContent, Section, SplitCard } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import type { MemoryFile } from "@/lib/types";
import MemoryHistory from "@/sections/settings/MemoryHistory";

const MEMORY_INDEX = "MEMORY.md";
// The aside entry for the history; no file path starts with a space.
const HISTORY = " history";

/** MEMORY.md first, then the other files by path. */
export function sortMemoryFiles(files: MemoryFile[]): MemoryFile[] {
  return [...files].sort((a, b) =>
    a.path === MEMORY_INDEX
      ? -1
      : b.path === MEMORY_INDEX
        ? 1
        : a.path.localeCompare(b.path)
  );
}

/** A chat link whose composer is filled with a request to change memory. It
 * does not send, so the user finishes the request. */
export function useEditMemoryLink(): (path: string | null) => void {
  const t = useTranslations("settings.memory");
  const navigation = useNavigation();
  return (path) => {
    const params = new URLSearchParams({
      [SEARCH_PARAM_NAMES.USER_PROMPT]: path
        ? t("editPrompt.file", { path })
        : t("editPrompt.any"),
    });
    navigation.go(`/app?${params.toString()}`);
  };
}

interface MemoriesModalProps {
  /** The file shown first; MEMORY.md when unset. */
  initialPath?: string;
  onClose?: () => void;
}

/** What Onyx remembers about the user, read-only. Changes happen in chat. */
export default function MemoriesModal({
  initialPath,
  onClose,
}: MemoriesModalProps) {
  const t = useTranslations("settings.memory");
  const format = useFormatter();
  const { appName } = useSettings();
  const close = useModalClose(onClose);
  const { user, refreshUser } = useUser();
  const editMemory = useEditMemoryLink();
  const [selected, setSelected] = useState(initialPath ?? MEMORY_INDEX);

  // Once per open: refreshUser is a new function on every provider render.
  useEffect(() => {
    void refreshUser();
  }, []);

  const files = sortMemoryFiles(user?.personalization?.memories ?? []);
  // A file the caller asked for that no longer exists shows as missing, not as
  // another file.
  const missingPath =
    initialPath !== undefined &&
    selected === initialPath &&
    !files.some((file) => file.path === initialPath)
      ? initialPath
      : null;
  const shown =
    missingPath === null
      ? (files.find((file) => file.path === selected) ?? files[0])
      : undefined;
  // Without the memory tool, a chat cannot change memory.
  const canEdit = user?.personalization?.enable_memory_tool ?? true;

  return (
    <Modal open onOpenChange={(open) => !open && close?.()}>
      <Modal.Content width="lg" height="lg">
        <Modal.Header
          icon={SvgBrain}
          title={t("title")}
          description={t("modal.description", { appName })}
          onClose={close}
        />
        <Modal.Body padding={2}>
          {/* History stays open with no files left, so a deletion can be undone. */}
          <SplitCard
            minHeight={28}
            aside={
              <Section gap={0.25} alignItems="stretch" height="auto">
                {files.map((file) => (
                  <LineItemButton
                    key={file.path}
                    icon={SvgFileText}
                    title={file.path}
                    titleMaxLines={1}
                    state={
                      selected !== HISTORY && file.path === shown?.path
                        ? "selected"
                        : "empty"
                    }
                    selectVariant="select-heavy"
                    onClick={() => setSelected(file.path)}
                  />
                ))}
                <LineItemButton
                  icon={SvgHistory}
                  title={t("history.title")}
                  state={selected === HISTORY ? "selected" : "empty"}
                  selectVariant="select-heavy"
                  onClick={() => setSelected(HISTORY)}
                />
              </Section>
            }
          >
            {selected === HISTORY ? (
              <MemoryHistory />
            ) : !shown ? (
              <IllustrationContent
                size="md"
                illustration={SvgEmpty}
                title={
                  missingPath === null
                    ? t("empty.title")
                    : t("modal.missing.title", { path: missingPath })
                }
                description={
                  missingPath === null
                    ? t("empty.description", { appName })
                    : t("modal.missing.description")
                }
              />
            ) : (
              <>
                <Section
                  flexDirection="row"
                  justifyContent="between"
                  alignItems="center"
                  height="auto"
                  gap={1}
                >
                  <Text
                    as="p"
                    font="secondary-mono"
                    color="text-03"
                    maxLines={1}
                  >
                    {shown.path}
                  </Text>
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("modal.updated", {
                      date: format.dateTime(new Date(shown.updated_at), {
                        dateStyle: "medium",
                      }),
                    })}
                  </Text>
                </Section>
                <CompactMarkdown>{shown.content}</CompactMarkdown>
              </>
            )}
          </SplitCard>
        </Modal.Body>
        {canEdit && (
          <Modal.Footer>
            <Button
              icon={SvgEdit}
              onClick={() => {
                close?.();
                editMemory(
                  shown && shown.path !== MEMORY_INDEX ? shown.path : null
                );
              }}
            >
              {t("editButton.label")}
            </Button>
          </Modal.Footer>
        )}
      </Modal.Content>
    </Modal>
  );
}
