"use client";

import { useTranslations } from "next-intl";
import { MemoryToolPacket } from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { Button, Text, useCreateModal } from "@opal/components";
import { SvgMaximize2 } from "@opal/icons";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";
import { Section } from "@opal/layouts";
import {
  constructCurrentMemoryState,
  isMemoryWrite,
  MemoryState,
} from "./memoryStateUtils";

const MEMORY_INDEX = "MEMORY.md";

/** The step's status while running and once done, by command. */
function useMemoryStatus(state: MemoryState) {
  const t = useTranslations("chat.messages.timeline.memory");
  const path = state.path ?? MEMORY_INDEX;
  if (state.command === "search_chats") {
    const query = state.query ?? "";
    if (state.isComplete && !state.change) {
      const failed = t("searchFailed.status");
      return { status: failed, doneStatus: failed };
    }
    return {
      status: t("searching.status", { query }),
      doneStatus: t("searched.status", { query }),
    };
  }
  if (state.command === "view" && state.isComplete && !state.change) {
    const missing = t("missing.status", { path });
    return { status: missing, doneStatus: missing };
  }
  if (state.command === "view") {
    return state.path
      ? {
          status: t("reading.status", { path }),
          doneStatus: t("read.status", { path }),
        }
      : { status: t("checking.status"), doneStatus: t("checked.status") };
  }
  // A write that ended, or that the stream left open, with no change saved
  // nothing.
  const failed = t("failed.status");
  if (state.isComplete && !state.change) {
    return { status: failed, doneStatus: failed };
  }
  if (state.command === "delete") {
    return {
      status: t("deleting.status", { path }),
      doneStatus: state.change ? t("deleted.status", { path }) : failed,
    };
  }
  return {
    status: t("updating.status", { path }),
    doneStatus: state.change ? t("updated.status", { path }) : failed,
  };
}

interface OpenMemoryFileButtonProps {
  path: string;
}

/** Opens the memory window at the whole file a step changed. */
function OpenMemoryFileButton({ path }: OpenMemoryFileButtonProps) {
  const t = useTranslations("chat.messages.timeline.memory");
  const memoriesModal = useCreateModal();
  const label = t("openFile.tooltip", { path });
  return (
    <>
      <memoriesModal.Provider>
        <MemoriesModal initialPath={path} />
      </memoriesModal.Provider>
      <Button
        prominence="tertiary"
        size="2xs"
        icon={SvgMaximize2}
        tooltip={label}
        aria-label={label}
        onClick={() => memoriesModal.toggle(true)}
      />
    </>
  );
}

/**
 * A memory call: reads show the file read, and writes show a diff of the
 * change. A failed write says nothing was saved.
 */
export const MemoryToolRenderer: MessageRenderer<MemoryToolPacket, {}> = ({
  packets,
  renderType,
  children,
}) => {
  const t = useTranslations("chat.messages.timeline.memory");
  const state = constructCurrentMemoryState(packets);
  const { status, doneStatus } = useMemoryStatus(state);
  const change = state.change;

  const content = state.noAccess ? (
    <Text as="p" font="secondary-body" color="text-03">
      {t("disabled.text")}
    </Text>
  ) : change && isMemoryWrite(change) && (change.removed || change.added) ? (
    <DiffBody
      title={change.path ?? MEMORY_INDEX}
      actions={
        change.command !== "delete" && (
          <OpenMemoryFileButton path={change.path ?? MEMORY_INDEX} />
        )
      }
      oldText={change.removed ?? ""}
      newText={change.added ?? ""}
    />
  ) : null;

  if (renderType === RenderType.HIGHLIGHT) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: false,
        timelineLayout: "content",
        content: (
          <Section gap={0.25} alignItems="stretch" height="auto">
            <Text as="p" color="text-02">
              {state.isComplete ? doneStatus : status}
            </Text>
            {content}
          </Section>
        ),
      },
    ]);
  }

  return children([
    {
      icon: STEP_ICONS.memory,
      status,
      doneStatus,
      supportsCollapsible: content !== null,
      timelineLayout: "timeline",
      content,
    },
  ]);
};
