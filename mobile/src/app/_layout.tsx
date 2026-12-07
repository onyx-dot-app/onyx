import "react-native-gesture-handler"; // must be first import
import "../global.css";

import { useEffect } from "react";
import { useColorScheme } from "react-native";
import { Stack } from "expo-router";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { KeyboardProvider } from "react-native-keyboard-controller";
import { SafeAreaProvider } from "react-native-safe-area-context";
import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { StatusBar } from "expo-status-bar";
import * as SplashScreen from "expo-splash-screen";
import { vars } from "nativewind";
import { varsLight, varsDark } from "@onyx-ai/shared/native";
import { PortalHost } from "@rn-primitives/portal";

import {
  dehydrateOptions,
  persister,
  persistMaxAge,
  queryClient,
} from "@/query/client";
import { bindAppStateFocus } from "@/query/focus";
import { bindOnlineManager } from "@/query/online";
import { SidebarProvider } from "@/components/sidebar";
import { ToastHost } from "@/components/ui/ToastHost";
import { AuthGate } from "@/components/auth/AuthGate";

SplashScreen.preventAutoHideAsync();

const lightTheme = vars(varsLight);
const darkTheme = vars(varsDark);

export default function RootLayout() {
  const colorScheme = useColorScheme();
  const themeVars = colorScheme === "dark" ? darkTheme : lightTheme;

  useEffect(() => {
    const unbindOnline = bindOnlineManager();
    const unbindFocus = bindAppStateFocus();

    void SplashScreen.hideAsync();

    return () => {
      unbindOnline();
      unbindFocus();
    };
  }, []);

  return (
    <GestureHandlerRootView style={themeVars} className="flex-1">
      <KeyboardProvider>
        <SafeAreaProvider>
          <PersistQueryClientProvider
            client={queryClient}
            persistOptions={{
              persister,
              maxAge: persistMaxAge,
              dehydrateOptions,
            }}
          >
            <SidebarProvider>
              <StatusBar style="auto" />
              <AuthGate>
                <Stack screenOptions={{ headerShown: false }} />
              </AuthGate>
              <ToastHost />
              <PortalHost />
            </SidebarProvider>
          </PersistQueryClientProvider>
        </SafeAreaProvider>
      </KeyboardProvider>
    </GestureHandlerRootView>
  );
}
