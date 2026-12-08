"use client";

import { useTranslations } from "next-intl";
import { SvgBrain } from "@opal/icons";
import { Tooltip, useCreateModal } from "@opal/components";
import Tag from "@/refresh-components/buttons/Tag";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";
import type { MemoryChange } from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";

interface MemoryTagWithTooltipProps {
  /** The memory changes a response saved. */
  changes: MemoryChange[];
}

/** "Updated memory"; a click opens the memory window at the first changed
 * file. */
export function MemoryTagWithTooltip({ changes }: MemoryTagWithTooltipProps) {
  const t = useTranslations("chat.messages.timeline.memoryTag");
  const memoriesModal = useCreateModal();
  const first = changes[0];
  if (!first) return null;

  return (
    <>
      <memoriesModal.Provider>
        <MemoriesModal
          initialPath={
            first.command === "delete" ? undefined : (first.path ?? undefined)
          }
          showEditInput={false}
        />
      </memoriesModal.Provider>
      <Tooltip side="bottom" tooltip={t("view.tooltip")}>
        <Tag
          icon={SvgBrain}
          label={t("updated.label", { count: changes.length })}
          onClick={(event) => {
            // The card header folds on click; the tag must not.
            event?.stopPropagation();
            memoriesModal.toggle(true);
          }}
        />
      </Tooltip>
    </>
  );
}
