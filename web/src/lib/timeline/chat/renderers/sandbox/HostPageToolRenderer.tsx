import { type ComponentProps, useEffect } from "react";
import { useTranslations } from "next-intl";
import { SvgExternalLink } from "@opal/icons";
import { escapeMarkdown, markdown } from "@opal/utils";
import {
  PacketType,
  readCustomToolCall,
  type CustomToolPacket,
  type Packet,
} from "@/app/app/services/streamingModels";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import {
  HOST_PAGE_TOOL_NAME,
  hostedPageResult,
  type HostedPageResult,
} from "@/lib/hostedPages/stream";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";

export function isHostPageToolPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.CUSTOM_TOOL_START &&
    packet.obj.tool_name === HOST_PAGE_TOOL_NAME
  );
}

export function HostPageToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<CustomToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline.sandbox.hostPage");
  const { failed, isComplete } = readCustomToolCall(packets);
  let page: HostedPageResult | null = null;
  for (const { obj } of packets) page ??= hostedPageResult(obj);

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  const title = (phase: "running" | "failed" | "done") =>
    markdown(
      t("status", {
        phase,
        name: page ? escapeMarkdown(publishedFileLabel(page)) : "",
      })
    );

  return children([
    {
      icon: SvgExternalLink,
      status: title("running"),
      // A call that never ended keeps its running title.
      doneStatus: isComplete
        ? title(failed || !page ? "failed" : "done")
        : null,
      content: null,
    },
  ]);
}
