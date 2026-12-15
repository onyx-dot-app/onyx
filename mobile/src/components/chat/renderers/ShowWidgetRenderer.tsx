// A visual from a web chat. Mobile has no sandboxed web view for model-written code, so one quiet
// row names the visual and points to the web, where it renders. A stopped call shows the same row.
import { useEffect, useRef } from "react";
import { View } from "react-native";

import { Packet, PacketType, ShowWidgetStart } from "@/chat/streamingModels";
import { timelineTokens } from "@/components/chat/timeline/primitives/timelineTokens";
import { Text } from "@/components/ui/text";
import SvgBarChartSmall from "@/icons/bar-chart-small";

import type { FullChatState, MessageRenderer } from "./timelineContract";

export const OPEN_ON_WEB_NOTE = "Open this chat on the web to see this visual.";

const bodyStyle = { paddingLeft: timelineTokens.timelineCommonTextPadding };

export const ShowWidgetRenderer: MessageRenderer<Packet, FullChatState> = ({
  packets,
  onComplete,
  stopPacketSeen,
  children,
}) => {
  const start = packets.find(
    (packet): packet is Packet & { obj: ShowWidgetStart } =>
      packet.obj.type === PacketType.SHOW_WIDGET_START,
  );
  const ended =
    stopPacketSeen ||
    packets.some(
      (packet) =>
        packet.obj.type === PacketType.SECTION_END ||
        packet.obj.type === PacketType.ERROR,
    );

  // `onComplete`'s identity changes each parent render, so a ref fires it once.
  const completedRef = useRef(false);
  useEffect(() => {
    if (ended && !completedRef.current) {
      completedRef.current = true;
      onComplete();
    }
  }, [ended, onComplete]);

  return children([
    {
      icon: SvgBarChartSmall,
      status: start?.obj.title || null,
      content: (
        <View style={bodyStyle}>
          <Text font="secondary-body" color="text-03">
            {OPEN_ON_WEB_NOTE}
          </Text>
        </View>
      ),
    },
  ]);
};

export default ShowWidgetRenderer;
