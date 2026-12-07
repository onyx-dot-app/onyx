import type { ComponentType, ReactElement } from "react";

import { MinimalAgent } from "@/chat/agents";
import { CitationMap, SearchDoc } from "@/chat/contracts/documents";
import { Packet, StopReason } from "@/chat/streamingModels";
import type { IconFunctionComponent } from "@/icons/types";

export enum RenderType {
  HIGHLIGHT = "highlight",
  FULL = "full",
  COMPACT = "compact",
  INLINE = "inline",
}

export type TimelineLayout = "timeline" | "content";

export type TimelineSurfaceBackground = "tint" | "transparent" | "error";

export interface RendererResult {
  icon: IconFunctionComponent | null;
  status: string | ReactElement | null;
  content: ReactElement;
  supportsCollapsible?: boolean;
  alwaysCollapsible?: boolean;
  timelineLayout?: TimelineLayout;
  noPaddingRight?: boolean;
  surfaceBackground?: TimelineSurfaceBackground;
}

export type RendererOutput = RendererResult[];

export interface FullChatState {
  agent: MinimalAgent | null;
  citations?: CitationMap;
  documentMap?: Map<string, SearchDoc>;
  openSource?: (doc: SearchDoc) => void;
  openFullText?: (groupKey: string) => void;
}

export type MessageRenderer<
  T extends Packet,
  S extends Partial<FullChatState>,
> = ComponentType<{
  packets: T[];
  state: S;
  messageNodeId?: number;
  hasTimelineThinking?: boolean;
  onComplete: () => void;
  renderType: RenderType;
  animate: boolean;
  stopPacketSeen: boolean;
  stopReason?: StopReason;
  isLastStep?: boolean;
  children: (result: RendererOutput) => ReactElement;
}>;

export type DispatchRenderer = MessageRenderer<Packet, FullChatState>;

export interface TimelineRendererResult extends RendererResult {
  isExpanded: boolean;
  onToggle: () => void;
  renderType: RenderType;
  isLastStep: boolean;
  timelineLayout: TimelineLayout;
}
