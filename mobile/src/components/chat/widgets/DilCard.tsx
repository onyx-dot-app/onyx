import { useCallback, useState } from "react";
import { View } from "react-native";
import { Button } from "@/components/ui/button";
import { Text } from "@/components/ui/text";
import { copyText } from "@/chat/copyText";
import { ShimmerText } from "@/components/chat/timeline/ShimmerText";
import { VisualCard } from "./VisualCard";
import { Notice } from "./WidgetFrame";

/**
 * A `dil` answer card. The server's card frame draws it with the web
 * renderer. A pending card is one that the model still writes.
 */
export function DilCard({
  code,
  cacheKey,
  pending,
  question,
}: {
  code: string;
  cacheKey: string;
  pending?: boolean;
  /** The message that the card answers. */
  question?: string;
}) {
  const [failed, setFailed] = useState(false);
  const onError = useCallback(() => setFailed(true), []);
  if (pending)
    return (
      <View className="py-8">
        <ShimmerText>Drawing</ShimmerText>
      </View>
    );
  if (failed)
    return (
      <View className="gap-8">
        <View className="flex-row items-center justify-between gap-8">
          <Notice>Could not display this card.</Notice>
          <Button
            size="md"
            prominence="tertiary"
            onPress={() => void copyText(code)}
          >
            Copy
          </Button>
        </View>
        <Text selectable font="main-content-mono">
          {code}
        </Text>
      </View>
    );
  return (
    <VisualCard
      title={/<card\b[^>]*\btitle="([^"]+)"/.exec(code)?.[1] ?? "Answer card"}
      cacheKey={cacheKey}
      code={code}
      status="complete"
      diagram="dil"
      question={question}
      onDiagramError={onError}
    />
  );
}
