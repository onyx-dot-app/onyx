// Top-anchored FlashList mirroring web (short chats read top→down). Streaming auto-follow, the
// scroll-up-to-pause behavior, and the floating jump chevron all live in useChatAutoScroll; it honors
// the app-wide autoScroll setting.
import { useCallback, useEffect, useRef } from "react";
import { Pressable, View } from "react-native";
import { FlashList, FlashListRef } from "@shopify/flash-list";

import { Message } from "@/chat/interfaces";
import { MinimalAgent } from "@/chat/agents";
import { contentSignature } from "@/chat/autoScroll";
import { useToolApprovalUi } from "@/chat/toolApprovals";
import { MessageRow } from "@/components/chat/MessageRow";
import { Icon } from "@/components/ui/icon";
import { useChatAutoScroll } from "@/hooks/useChatAutoScroll";
import { useSettings } from "@/state/settingsStore";
import SvgChevronDown from "@/icons/chevron-down";

interface MessageListProps {
  messages: Message[];
  agent: MinimalAgent | null;
}

const FAB_SHADOW = {
  shadowColor: "#000000",
  shadowOffset: { width: 0, height: 2 },
  shadowOpacity: 0.12,
  shadowRadius: 8,
  elevation: 4,
} as const;

function keyExtractor(item: Message): string {
  return String(item.nodeId);
}

export function MessageList({ messages, agent }: MessageListProps) {
  const listRef = useRef<FlashListRef<Message>>(null);
  const autoScrollEnabled = useSettings((state) => state.autoScrollEnabled);
  const {
    onLoad,
    onLayout,
    onScroll,
    onScrollBeginDrag,
    onContentSizeChange,
    scrollToBottom,
    showScrollButton,
    maintainVisibleContentPosition,
  } = useChatAutoScroll(listRef, {
    enabled: autoScrollEnabled,
    contentSignature: contentSignature(messages),
  });

  // A blocked send points at the waiting approval card, which ends the latest turn.
  const approvalNudge = useToolApprovalUi((state) => state.nudgeSeq);
  const seenNudge = useRef(approvalNudge);
  useEffect(() => {
    if (approvalNudge === seenNudge.current) return;
    seenNudge.current = approvalNudge;
    scrollToBottom();
  }, [approvalNudge, scrollToBottom]);

  // `key` is load-bearing. FlashList pools its ViewHolder React keys and re-hands them to different
  // items, so an unkeyed row inherits a scrolled-away turn's state — timeline expansion, active
  // branch tab, open sources sheet. `keyExtractor` doesn't help: it supplies the stable id, not the
  // React key.
  const renderItem = useCallback(
    ({ item }: { item: Message }) => (
      <MessageRow
        key={item.nodeId}
        node={item}
        agent={agent}
        question={
          messages.find(
            (m) => m.type === "user" && m.nodeId === item.parentNodeId,
          )?.message
        }
      />
    ),
    [agent, messages],
  );

  return (
    <View className="flex-1" onLayout={onLayout}>
      <FlashList
        ref={listRef}
        data={messages}
        renderItem={renderItem}
        keyExtractor={keyExtractor}
        onLoad={onLoad}
        onScroll={onScroll}
        onScrollBeginDrag={onScrollBeginDrag}
        onContentSizeChange={onContentSizeChange}
        scrollEventThrottle={16}
        maintainVisibleContentPosition={maintainVisibleContentPosition}
        contentContainerStyle={{ paddingHorizontal: 16, paddingVertical: 8 }}
      />
      {showScrollButton ? (
        <View
          pointerEvents="box-none"
          className="absolute inset-x-0 bottom-16 items-center"
        >
          <Pressable
            onPress={scrollToBottom}
            accessibilityRole="button"
            accessibilityLabel="Scroll to bottom"
            style={FAB_SHADOW}
            className="h-36 w-36 items-center justify-center rounded-full border border-border-01 bg-background-neutral-00 active:bg-background-tint-02"
          >
            <Icon as={SvgChevronDown} size={20} className="text-text-03" />
          </Pressable>
        </View>
      ) : null}
    </View>
  );
}
