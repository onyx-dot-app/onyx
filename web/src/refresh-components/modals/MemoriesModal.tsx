"use client";

import { useEffect, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  LineItemButton,
  Modal,
  Text,
  useModalClose,
} from "@opal/components";
import { SvgBrain, SvgFileText } from "@opal/icons";
import { SvgEmpty } from "@opal/illustrations";
import { LineLoader } from "@opal/loaders";
import { IllustrationContent, Section, SplitCard } from "@opal/layouts";
import { useUser } from "@/providers/UserProvider";
import { useSettings } from "@/lib/settings/hooks";
import type { MemoryFile } from "@/lib/types";
import MemoryFileLines from "@/sections/settings/MemoryFileLines";
import MemoryEditInput from "@/sections/settings/MemoryEditInput";
import MemoryFileTree from "@/sections/settings/MemoryFileTree";

const MEMORY_INDEX = "MEMORY.md";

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

interface MemoriesModalProps {
  /** The file shown first; MEMORY.md when unset. */
  initialPath?: string;
  /** The input that starts a chat to change memory. Off when the window
   * opens from a chat, where the user already is. */
  showEditInput?: boolean;
  onClose?: () => void;
}

/** What Onyx remembers about the user, read-only. Changes happen in chat. */
export default function MemoriesModal({
  initialPath,
  showEditInput = true,
  onClose,
}: MemoriesModalProps) {
  const t = useTranslations("settings.memory");
  const format = useFormatter();
  const close = useModalClose(onClose);
  const { user, refreshUser } = useUser();
  const settings = useSettings();
  const { appName } = settings;
  const [selected, setSelected] = useState(initialPath ?? MEMORY_INDEX);
  // The files as of this open; the cached user can predate a new file.
  const [refresh, setRefresh] = useState<"pending" | "done" | "failed">(
    "pending"
  );

  // Once per open: refreshUser is a new function on every provider render.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- refetches the user from the server once when the modal opens
  useEffect(() => {
    refreshUser().then(
      (ok) => setRefresh(ok ? "done" : "failed"),
      () => setRefresh("failed")
    );
  }, []);

  const files = sortMemoryFiles(user?.personalization?.memories ?? []);
  // A file that a caller or a link asked for and that no longer exists shows
  // as missing, not as another file. MEMORY.md is only the default choice.
  const asked =
    files.some((file) => file.path === selected) ||
    (selected === MEMORY_INDEX && initialPath === undefined)
      ? null
      : selected;
  const shown =
    asked === null
      ? (files.find((file) => file.path === selected) ?? files[0])
      : undefined;
  // Until the refresh ends, a file can still arrive.
  const loading = refresh === "pending" && (asked !== null || !shown);
  const missingPath = refresh === "done" ? asked : null;
  // Without memory or the memory tool, a chat cannot change memory.
  const canEdit =
    (settings.memory_enabled ?? true) &&
    (user?.personalization?.enable_memory_tool ?? true);

  return (
    <Modal open onOpenChange={(open) => !open && close?.()}>
      <Modal.Content
        width="lg"
        height="full"
        bottomSlot={
          showEditInput &&
          canEdit && <MemoryEditInput onSend={() => close?.()} />
        }
      >
        <Modal.Header
          icon={SvgBrain}
          title={t("title")}
          description={t("modal.description", { appName })}
          onClose={close}
        />
        <Modal.Body padding={2} height="full">
          <SplitCard
            fill
            resizable
            resizeLabel={t("modal.resize")}
            aside={
              <Section gap={0} alignItems="stretch" height="auto">
                {files.some((file) => file.path === MEMORY_INDEX) && (
                  <LineItemButton
                    icon={SvgFileText}
                    title={MEMORY_INDEX}
                    titleMaxLines={1}
                    font="secondary-body"
                    state={shown?.path === MEMORY_INDEX ? "selected" : "empty"}
                    selectVariant="select-heavy"
                    onClick={() => setSelected(MEMORY_INDEX)}
                  />
                )}
                <MemoryFileTree
                  paths={files
                    .map((file) => file.path)
                    .filter((path) => path !== MEMORY_INDEX)}
                  selected={shown?.path}
                  onSelect={setSelected}
                />
              </Section>
            }
          >
            {loading ? (
              <LineLoader lines={3} width="2/3" />
            ) : !shown ? (
              <IllustrationContent
                size="md"
                illustration={SvgEmpty}
                title={
                  missingPath !== null
                    ? t("modal.missing.title", { path: missingPath })
                    : refresh === "failed"
                      ? t("modal.loadFailed.title")
                      : t("empty.title")
                }
                description={
                  missingPath !== null
                    ? t("modal.missing.description")
                    : refresh === "failed"
                      ? t("modal.loadFailed.description")
                      : t("empty.description", { appName })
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
                <MemoryFileLines
                  file={shown}
                  onOpenFile={setSelected}
                  onOpenChat={() => close?.()}
                />
              </>
            )}
          </SplitCard>
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
