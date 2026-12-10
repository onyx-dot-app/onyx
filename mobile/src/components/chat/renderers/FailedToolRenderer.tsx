import { useEffect } from "react";
import { isFailedCustomToolDelta } from "@onyx-ai/shared/utils";
import { PacketType } from "@/chat/streamingModels";
import { getToolName } from "@/chat/timeline/toolDisplay";
import { Text } from "@/components/ui/text";
import SvgAlertCircle from "@/icons/alert-circle";
import type { DispatchRenderer } from "./timelineContract";

export const FailedToolRenderer: DispatchRenderer = ({
  packets,
  onComplete,
  children,
}) => {
  const failure = packets.find(({ obj }) => isFailedCustomToolDelta(obj))?.obj;
  const detail =
    failure?.type === PacketType.CUSTOM_TOOL_DELTA
      ? failure.error?.message
      : null;
  useEffect(() => {
    onComplete();
  }, [onComplete]);
  return children([
    {
      icon: SvgAlertCircle,
      status: `${getToolName(packets)} failed`,
      content: detail ? <Text>{detail}</Text> : <></>,
      surfaceBackground: "error",
    },
  ]);
};
