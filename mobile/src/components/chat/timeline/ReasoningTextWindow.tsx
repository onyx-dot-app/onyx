// Mobile's port of web's ExpandableTextDisplay — the collapsed half. The expanded reader is
// ReasoningTextSheet, which the message row owns (see `onExpand`).
//
// Must be a ScrollView, not a clipping View: the markdown is a native measure leaf and both
// platforms clamp its height to Yoga's AtMost constraint (iOS `ENRMClampMeasuredSize`, Android
// `MeasurementStore` AT_MOST), so it never overflows and no `justifyContent` trick shifts it.
// A ScrollView measures its content unbounded, which is what makes following the stream possible.
import { useCallback, useRef, useState } from "react";
import { ScrollView, View } from "react-native";

import { StreamingMarkdown } from "@/components/chat/StreamingMarkdown";
import { Button } from "@/components/ui/button";
import SvgExpand from "@/icons/expand";

const MAX_LINES = 8;
const LINE_HEIGHT = 24;
export const REASONING_WINDOW_MAX_HEIGHT = MAX_LINES * LINE_HEIGHT;

export interface ReasoningTextWindowProps {
  displayContent: string;
  isStreaming: boolean;
  onExpand?: () => void;
}

export function ReasoningTextWindow({
  displayContent,
  isStreaming,
  onExpand,
}: ReasoningTextWindowProps) {
  const scrollRef = useRef<ScrollView>(null);
  const [overflows, setOverflows] = useState(false);

  const canScroll = overflows && !isStreaming;

  const handleContentSizeChange = useCallback(
    (_width: number, height: number) => {
      setOverflows(height > REASONING_WINDOW_MAX_HEIGHT);
      if (isStreaming) {
        scrollRef.current?.scrollToEnd({ animated: false });
      }
    },
    [isStreaming],
  );

  return (
    <View>
      <ScrollView
        ref={scrollRef}
        style={{ maxHeight: REASONING_WINDOW_MAX_HEIGHT }}
        onContentSizeChange={handleContentSizeChange}
        scrollEnabled={canScroll}
        alwaysBounceVertical={false}
        nestedScrollEnabled
        showsVerticalScrollIndicator={canScroll}
      >
        <StreamingMarkdown
          content={displayContent}
          isStreaming={isStreaming}
          variant="muted"
        />
      </ScrollView>

      {overflows && onExpand ? (
        <View className="mt-4 flex-row justify-end">
          <Button
            prominence="tertiary"
            size="sm"
            rightIcon={SvgExpand}
            onPress={onExpand}
          >
            View full text
          </Button>
        </View>
      ) : null}
    </View>
  );
}

export default ReasoningTextWindow;
