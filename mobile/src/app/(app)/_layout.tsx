import { View } from "react-native";
import { Stack } from "expo-router";

import { AppSidebar } from "@/components/chat/AppSidebar";
import { ChatSurface } from "@/components/chat/ChatSurface";
import { ComposerDraftProvider } from "@/components/chat/ComposerDraftProvider";
import { UploadReconciler } from "@/components/chat/UploadReconciler";

export default function AppLayout() {
  return (
    <ComposerDraftProvider>
      <View className="flex-1">
        <Stack screenOptions={{ headerShown: false }} />
        <ChatSurface />
        <AppSidebar />
        <UploadReconciler />
      </View>
    </ComposerDraftProvider>
  );
}
