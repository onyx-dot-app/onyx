import { View } from "react-native";

import { Text } from "@/components/ui/text";

export function UserMessageBubble({ text }: { text: string }) {
  return (
    <View className="max-w-[85%] rounded-t-16 rounded-bl-16 bg-background-tint-02 px-12 py-8">
      <Text font="main-ui-body" color="text-05">
        {text}
      </Text>
    </View>
  );
}
