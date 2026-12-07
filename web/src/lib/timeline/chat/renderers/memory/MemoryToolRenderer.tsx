"use client";

import { useTranslations } from "next-intl";
import { MemoryToolPacket } from "@/app/app/services/streamingModels";
import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { constructCurrentMemoryState } from "./memoryStateUtils";
import { SvgMaximize2 } from "@opal/icons";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { Button, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";
import { useCreateModal } from "@opal/components";

/** One memory save in the timeline: what happened to it, then its text. */
export const MemoryToolRenderer: MessageRenderer<MemoryToolPacket, {}> = ({
  packets,
  renderType,
  children,
}) => {
  const t = useTranslations("chat.messages.timeline");
  const memoryState = constructCurrentMemoryState(packets);
  const {
    hasStarted,
    noAccess,
    memoryText,
    operation,
    failed,
    memoryId,
    index,
  } = memoryState;
  const memoriesModal = useCreateModal();
  const isHighlight = renderType === RenderType.HIGHLIGHT;

  if (!hasStarted) {
    return children([
      {
        icon: STEP_ICONS.edit,
        status: t("memory.default.status"),
        content: null,
        supportsCollapsible: false,
        timelineLayout: "timeline",
      },
    ]);
  }

  if (noAccess) {
    const content = (
      <Text as="p" font="secondary-body" color="text-03">
        {t("memory.disabled.text")}
      </Text>
    );

    if (isHighlight) {
      return children([
        {
          icon: null,
          status: null,
          supportsCollapsible: false,
          timelineLayout: "content",
          content: (
            <div className="flex flex-col">
              <div className="mb-1">
                <Text as="p" color="text-02">
                  {t("memory.default.status")}
                </Text>
              </div>
              {content}
            </div>
          ),
        },
      ]);
    }

    return children([
      {
        icon: STEP_ICONS.edit,
        status: t("memory.default.status"),
        supportsCollapsible: false,
        timelineLayout: "timeline",
        content,
      },
    ]);
  }

  const statusLabel = t("memory.updating.status");
  const unsavedStatusLabel = failed
    ? t("memory.failed.status")
    : t("memory.notUpdated.status");
  const doneStatusLabel =
    operation === null ? unsavedStatusLabel : t("memory.updated.status");

  const memoryContent = (
    <div className="flex flex-col">
      <memoriesModal.Provider>
        <MemoriesModal
          initialTargetMemoryId={memoryId}
          initialTargetIndex={index}
          highlightOnOpen
        />
      </memoriesModal.Provider>
      {memoryText ? (
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="start"
          gap={1}
          height="fit"
        >
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            wordWrap="wrap-break-word"
          >
            {memoryText}
          </Text>
          <Button
            prominence="internal"
            size="sm"
            icon={SvgMaximize2}
            interaction={memoriesModal.isOpen ? "active" : undefined}
            tooltip={t("memory.viewMemoriesButton.tooltip")}
            onClick={(e) => {
              e.stopPropagation();
              memoriesModal.toggle(true);
            }}
          />
        </Section>
      ) : null}
    </div>
  );

  if (isHighlight) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: false,
        timelineLayout: "content",
        content: (
          <div className="flex flex-col">
            <div className="mb-1">
              <Text as="p" color="text-02">
                {statusLabel}
              </Text>
            </div>
            {memoryContent}
          </div>
        ),
      },
    ]);
  }

  return children([
    {
      icon: STEP_ICONS.edit,
      status: statusLabel,
      doneStatus: doneStatusLabel,
      supportsCollapsible: false,
      timelineLayout: "timeline",
      content: memoryText ? memoryContent : null,
    },
  ]);
};
