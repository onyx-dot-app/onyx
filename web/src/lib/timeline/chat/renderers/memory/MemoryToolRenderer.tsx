"use client";

import { useTranslations } from "next-intl";
import { MemoryToolPacket } from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { Button, Text, useCreateModal } from "@opal/components";
import { SvgMaximize2 } from "@opal/icons";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";
import { Section } from "@opal/layouts";
import {
  constructCurrentMemoryState,
  isMemoryRead,
  isMemoryWrite,
  MemoryState,
  PAST_CHAT_COMMANDS,
} from "./memoryStateUtils";

/** The step's status while running and once done. Memory steps do not name
 * files: users need not know how memory is stored. */
function useMemoryStatus(state: MemoryState) {
  const t = useTranslations("chat.messages.timeline.memory");
  if (state.command === "search_personal_context") {
    const query = state.query ?? "";
    if (state.isComplete && !state.change) {
      const failed = t("searchContextFailed.status");
      return { status: failed, doneStatus: failed };
    }
    return {
      status: t("searchingContext.status", { query }),
      doneStatus: t("searchedContext.status", { query }),
    };
  }
  if (
    state.command === "search_past_chats" ||
    state.command === "search_chats"
  ) {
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
  if (state.command === "recent_chats") {
    if (state.isComplete && !state.change) {
      const failed = t("listChatsFailed.status");
      return { status: failed, doneStatus: failed };
    }
    return {
      status: t("listingChats.status"),
      doneStatus: t("listedChats.status"),
    };
  }
  if (state.command === "read_chat") {
    if (state.isComplete && !state.change) {
      const failed = t("readChatFailed.status");
      return { status: failed, doneStatus: failed };
    }
    return {
      status: t("readingChat.status"),
      doneStatus: t("readChat.status"),
    };
  }
  if (isMemoryRead(state.command)) {
    // A read that ended with no result read nothing.
    if (state.isComplete && !state.change) {
      const failed = t("checkFailed.status");
      return { status: failed, doneStatus: failed };
    }
    return { status: t("checking.status"), doneStatus: t("checked.status") };
  }
  // A call that ended without changing memory, such as a `bio` call that
  // found the fact already saved.
  if (state.change && !isMemoryWrite(state.change)) {
    return { status: t("checking.status"), doneStatus: t("checked.status") };
  }
  // A write that ended, or that the stream left open, with no change saved
  // nothing.
  const failed = t("failed.status");
  if (state.isComplete && !state.change) {
    return { status: failed, doneStatus: failed };
  }
  return {
    status: t("updating.status"),
    doneStatus: state.change ? t("updated.status") : failed,
  };
}

interface ViewMemoryButtonProps {
  /** The file to open at; the memory index when unset. */
  path: string | undefined;
}

/** Opens the memory window at the file a step read or changed. */
function ViewMemoryButton({ path }: ViewMemoryButtonProps) {
  const t = useTranslations("chat.messages.timeline.memory");
  const memoriesModal = useCreateModal();
  const label = t("view.tooltip");
  return (
    <>
      <memoriesModal.Provider>
        <MemoriesModal initialPath={path} showEditInput={false} />
      </memoriesModal.Provider>
      <Button
        prominence="tertiary"
        size="2xs"
        icon={SvgMaximize2}
        tooltip={label}
        aria-label={label}
        onClick={(e) => {
          e.stopPropagation();
          memoriesModal.toggle(true);
        }}
      />
    </>
  );
}

/**
 * A memory call: "Checking memory" for a read and "Updating memory" for a
 * write, with a button that opens the memory window once it is done. A
 * failed write says nothing was saved.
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
  ) : null;
  // A deleted file is gone, so the window opens at the index.
  const viewButton =
    change && !PAST_CHAT_COMMANDS.has(change.command) && !state.noAccess ? (
      <ViewMemoryButton
        path={
          change.command === "delete" ? undefined : (change.path ?? undefined)
        }
      />
    ) : undefined;

  if (renderType === RenderType.HIGHLIGHT) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: false,
        timelineLayout: "content",
        content: (
          <Section gap={0.25} alignItems="stretch" height="auto">
            <Section
              flexDirection="row"
              gap={0.25}
              alignItems="center"
              justifyContent="start"
              height="auto"
            >
              <Text as="p" color="text-02">
                {state.isComplete ? doneStatus : status}
              </Text>
              {viewButton}
            </Section>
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
      headerAccessory: viewButton,
      supportsCollapsible: content !== null,
      timelineLayout: "timeline",
      content,
    },
  ]);
};
