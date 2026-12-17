import { useState } from "react";
import { Modal, Platform, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Button } from "@/components/ui/button";
import { Text } from "@/components/ui/text";
import SvgExpand from "@/icons/expand";
import SvgX from "@/icons/x";
import { Notice, WidgetFrame, type VisualProps } from "./WidgetFrame";

export function VisualCard(props: VisualProps) {
  const [expanded, setExpanded] = useState(false);
  const { status, title, code } = props;
  if (Platform.OS === "web")
    return (
      <View>
        <Text>{title.replace(/_/g, " ")}</Text>
        <Text font="secondary-body" color="text-03">
          Open this chat on the web to see this visual.
        </Text>
      </View>
    );
  const show = !!code.trim() || status === "streaming";
  return (
    <View>
      {show && <WidgetFrame key={props.cacheKey} {...props} zoom={false} />}
      <View className="flex-row items-center justify-end gap-8">
        {status === "stopped" && <Notice>Drawing stopped.</Notice>}
        {status === "failed" && <Notice>Could not finish this visual.</Notice>}
        {show && (
          <Button
            icon={SvgExpand}
            accessibilityLabel="Expand"
            size="md"
            prominence="tertiary"
            onPress={() => setExpanded(true)}
          />
        )}
      </View>
      {expanded && (
        <Modal animationType="fade" onRequestClose={() => setExpanded(false)}>
          <SafeAreaView className="flex-1 bg-background-neutral-00">
            <View className="flex-row justify-end">
              <Button
                icon={SvgX}
                accessibilityLabel="Close"
                prominence="tertiary"
                onPress={() => setExpanded(false)}
              />
            </View>
            <WidgetFrame {...props} zoom />
          </SafeAreaView>
        </Modal>
      )}
    </View>
  );
}
