"use client";

import { useRef } from "react";
import { useTranslations } from "next-intl";
import { Code, CopyButton, Popover, ShadowDiv, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  PLACEMENT_PROPS,
  type PopoverPlacement,
} from "@/views/admin/connectors/ConnectorDetailPage/popoverPlacement";

export interface StackTracePopoverContentProps {
  runId: number;
  trace: string;
  placement: PopoverPlacement;
}

const HEADER_TEXT_INSET = 1 + 4 + 8 + 6;

/** A run's stack trace beside the side panel or below its card, with a copy button. The caller provides the Popover and its trigger. */
export default function StackTracePopoverContent({
  runId,
  trace,
  placement,
}: StackTracePopoverContentProps) {
  const t = useTranslations("admin.connector.activity");
  const focusRef = useRef<HTMLDivElement>(null);
  return (
    <Popover.Content
      width={120}
      {...PLACEMENT_PROPS[placement]}
      alignOffset={placement === "beside" ? -HEADER_TEXT_INSET : undefined}
      aria-label={t("tags.stackTrace")}
      onOpenAutoFocus={(event) => {
        event.preventDefault();
        focusRef.current?.focus();
      }}
    >
      <Section
        ref={focusRef}
        tabIndex={-1}
        alignItems="stretch"
        gap={1}
        padding={2}
        height="auto"
        className="min-h-0 outline-hidden"
      >
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          gap={1}
          height="fit"
          className="shrink-0"
        >
          <Section
            flexDirection="row"
            justifyContent="start"
            alignItems="center"
            gap={0.25}
            height="fit"
            className="min-w-0 flex-1"
          >
            <Text font="secondary-action" color="text-03" maxLines={1}>
              {t("trace.header", { id: runId })}
            </Text>
          </Section>
          <CopyButton
            prominence="tertiary"
            size="md"
            getCopyText={() => trace}
            aria-label={t("trace.copy")}
          />
        </Section>
        <ShadowDiv className="max-h-120 overflow-x-auto">
          <Code tint showCopyButton={false}>
            {trace}
          </Code>
        </ShadowDiv>
      </Section>
    </Popover.Content>
  );
}
