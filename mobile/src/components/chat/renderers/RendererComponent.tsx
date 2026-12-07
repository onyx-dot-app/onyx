import { memo } from "react";
import type { ComponentProps, ReactElement } from "react";

import { Packet, StopReason } from "@/chat/streamingModels";

import { findRenderer } from "./findRenderer";
import { RenderType } from "./timelineContract";
import type {
  DispatchRenderer,
  FullChatState,
  RendererOutput,
} from "./timelineContract";

function DispatchedRenderer({
  renderer: Renderer,
  ...rendererProps
}: { renderer: DispatchRenderer } & ComponentProps<DispatchRenderer>) {
  return <Renderer {...rendererProps} />;
}

interface RendererComponentProps {
  packets: Packet[];
  chatState: FullChatState;
  messageNodeId?: number;
  hasTimelineThinking?: boolean;
  onComplete: () => void;
  animate: boolean;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  children: (result: RendererOutput) => ReactElement;
}

function RendererComponentImpl({
  packets,
  chatState,
  messageNodeId,
  hasTimelineThinking,
  onComplete,
  animate,
  stopPacketSeen,
  stopReason,
  children,
}: RendererComponentProps) {
  const RendererFn = findRenderer(packets);

  if (!RendererFn) {
    return children([{ icon: null, status: null, content: <></> }]);
  }

  return (
    <DispatchedRenderer
      renderer={RendererFn}
      packets={packets}
      state={chatState}
      messageNodeId={messageNodeId}
      hasTimelineThinking={hasTimelineThinking}
      onComplete={onComplete}
      animate={animate}
      renderType={RenderType.FULL}
      stopPacketSeen={stopPacketSeen}
      stopReason={stopReason}
    >
      {children}
    </DispatchedRenderer>
  );
}

function areRendererPropsEqual(
  prev: RendererComponentProps,
  next: RendererComponentProps,
): boolean {
  return (
    prev.packets === next.packets &&
    prev.stopPacketSeen === next.stopPacketSeen &&
    prev.stopReason === next.stopReason &&
    prev.animate === next.animate &&
    prev.chatState.agent?.id === next.chatState.agent?.id &&
    prev.messageNodeId === next.messageNodeId
  );
}

export const RendererComponent = memo(
  RendererComponentImpl,
  areRendererPropsEqual,
);
