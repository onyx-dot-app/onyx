import { useCallback, useState } from "react";
import { Platform, View } from "react-native";
import * as Clipboard from "expo-clipboard";
import { Button } from "@/components/ui/button";
import { Text } from "@/components/ui/text";
import { toast } from "@/hooks/useToast";
import { VisualCard } from "./VisualCard";
import { Notice } from "./WidgetFrame";

export function MermaidCard({
  code,
  cacheKey,
}: {
  code: string;
  cacheKey: string;
}) {
  const [source, setSource] = useState(false);
  const [failed, setFailed] = useState(false);
  const onError = useCallback(() => setFailed(true), []);
  const title = code.match(/^\s*accTitle:\s*(.+)$/im)?.[1] ?? "Mermaid diagram";
  return (
    <View>
      <View className="flex-row items-center justify-end gap-8">
        {!failed && Platform.OS !== "web" && (
          <Button
            size="md"
            prominence="tertiary"
            onPress={() => setSource(!source)}
          >
            {source ? "Diagram" : "Code"}
          </Button>
        )}
        <Button
          size="md"
          prominence="tertiary"
          onPress={async () => {
            await Clipboard.setStringAsync(code);
            toast.success("Copied");
          }}
        >
          Copy
        </Button>
      </View>
      {failed && <Notice>Could not display this diagram.</Notice>}
      {source || failed ? (
        <Text selectable font="main-content-mono">
          {code}
        </Text>
      ) : (
        <VisualCard
          title={title}
          cacheKey={cacheKey}
          code={code}
          status="complete"
          onDiagramError={onError}
        />
      )}
    </View>
  );
}
