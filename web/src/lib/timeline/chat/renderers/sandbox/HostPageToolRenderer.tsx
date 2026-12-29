import { type ComponentProps, useEffect } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { SvgExternalLink } from "@opal/icons";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { escapeMarkdown, markdown } from "@opal/utils";
import {
  isFailedCustomToolDelta,
  PacketType,
  readCustomToolCall,
  type CustomToolPacket,
  type Packet,
} from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { SWR_KEYS } from "@/lib/swr-keys";

const HOST_PAGE_TOOL_NAME = "host_page";

export function isHostPageToolPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.CUSTOM_TOOL_START &&
    packet.obj.tool_name === HOST_PAGE_TOOL_NAME
  );
}

interface HostedPageResult {
  artifactId: string;
  name: string;
}

/** The page that the call hosted. Null while it runs and after it fails. */
function hostedPage(packets: readonly Packet[]): HostedPageResult | null {
  for (const { obj } of packets) {
    if (obj.type !== PacketType.CUSTOM_TOOL_DELTA) continue;
    if (isFailedCustomToolDelta(obj)) return null;
    const artifactId: unknown = obj.data?.library_file_id;
    const name: unknown = obj.data?.name;
    if (typeof artifactId === "string" && typeof name === "string") {
      return { artifactId, name };
    }
  }
  return null;
}

/** The agent's call that hosts a published HTML file as a page. */
export function HostPageToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<CustomToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline.sandbox.hostPage");
  const { mutate } = useSWRConfig();
  const { isComplete } = readCustomToolCall(packets);
  const page = hostedPage(packets);
  const artifactId = page?.artifactId;

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  // A file tab that opened before the call ended still shows the file as not
  // hosted.
  useEffect(() => {
    if (artifactId) void mutate(SWR_KEYS.hostedPageState(artifactId));
  }, [artifactId, mutate]);

  return children([
    {
      icon: SvgExternalLink,
      status: t("status", { phase: isComplete ? "failed" : "running" }),
      doneStatus: page
        ? markdown(
            t("named.status", {
              name: escapeMarkdown(stripBidiControls(page.name)),
            })
          )
        : null,
      content: null,
    },
  ]);
}
