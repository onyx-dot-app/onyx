import { Message } from "@/chat/interfaces";

export const AT_BOTTOM_THRESHOLD_PX = 48;

export interface ScrollMetrics {
  offsetY: number;
  contentHeight: number;
  viewportHeight: number;
}

export function distanceFromBottom(metrics: ScrollMetrics): number {
  return metrics.contentHeight - (metrics.offsetY + metrics.viewportHeight);
}

export function isWithinBottomBand(
  metrics: ScrollMetrics,
  threshold: number = AT_BOTTOM_THRESHOLD_PX,
): boolean {
  return distanceFromBottom(metrics) <= threshold;
}

export function contentSignature(messages: Message[]): string {
  const last = messages.length ? messages[messages.length - 1] : undefined;
  return `${messages.length}:${last?.nodeId ?? ""}:${last?.packets.length ?? 0}:${last?.message.length ?? 0}`;
}
