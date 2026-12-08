"use client";

import { useTranslations } from "next-intl";
import { SvgBrain, SvgMaximize2 } from "@opal/icons";
import { Button, Text, Tooltip, useCreateModal } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import Tag from "@/refresh-components/buttons/Tag";
import MemoriesModal from "@/refresh-components/modals/MemoriesModal";
import type { MemoryChange } from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";

interface MemoryTagWithTooltipProps {
  /** The memory changes a response saved. */
  changes: MemoryChange[];
}

interface MemoryChangeLineProps {
  change: MemoryChange;
}

function MemoryChangeLine({ change }: MemoryChangeLineProps) {
  const t = useTranslations("chat.messages.timeline.memoryTag");
  const path = change.path ?? "MEMORY.md";
  return (
    <Section gap={0.25} alignItems="start" height="auto">
      <Text as="p" font="secondary-mono" color="text-03" maxLines={1}>
        {path}
      </Text>
      <Text
        as="p"
        font="secondary-body"
        color="text-04"
        maxLines={3}
        wordWrap="wrap-break-word"
      >
        {change.command === "delete"
          ? t("deleted.text")
          : change.command === "rename"
            ? t("renamed.text")
            : (change.added ?? t("removed.text"))}
      </Text>
    </Section>
  );
}

/** "Updated memory", with the saved changes in a tooltip and a button that
 * opens the memory viewer at the changed file. */
export function MemoryTagWithTooltip({ changes }: MemoryTagWithTooltipProps) {
  const t = useTranslations("chat.messages.timeline.memoryTag");
  const memoriesModal = useCreateModal();
  const first = changes[0];
  if (!first) return null;

  const label = t("updated.label", { count: changes.length });
  const tag = <Tag icon={SvgBrain} label={label} />;

  return (
    <>
      <memoriesModal.Provider>
        <MemoriesModal
          initialPath={first.path ?? undefined}
          showEditInput={false}
        />
      </memoriesModal.Provider>
      {memoriesModal.isOpen ? (
        <span>{tag}</span>
      ) : (
        <Tooltip
          delayDuration={0}
          side="bottom"
          tooltip={
            <Section
              alignItems="stretch"
              padding={1}
              gap={1}
              height="auto"
              width="fit"
            >
              {changes.map((change, index) => (
                <MemoryChangeLine key={index} change={change} />
              ))}
              <ContentAction
                font="secondary-body"
                icon={SvgBrain}
                title={label}
                padding={0}
                titleColor="text-03"
                rightChildren={
                  <Button
                    prominence="tertiary"
                    size="sm"
                    icon={SvgMaximize2}
                    tooltip={t("view.tooltip")}
                    aria-label={t("view.tooltip")}
                    onClick={(e) => {
                      e.stopPropagation();
                      memoriesModal.toggle(true);
                    }}
                  />
                }
              />
            </Section>
          }
        >
          <span>{tag}</span>
        </Tooltip>
      )}
    </>
  );
}
