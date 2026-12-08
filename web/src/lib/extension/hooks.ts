"use client";

import { useEffect } from "react";
import { useTheme } from "next-themes";
import { CHROME_MESSAGE } from "@/lib/extension/constants";
import { getPanelOrigin } from "@/lib/extension/utils";
import {
  sendAuthRequiredMessage,
  sendMessageToParent,
} from "@/lib/extension/svc";

export function useSendAuthRequiredMessage(): void {
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- posts the auth-required message to the extension's parent window on mount
  useEffect(() => {
    sendAuthRequiredMessage();
  }, []);
}

export function useSendMessageToParent(): void {
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- posts the ready message to the extension's parent window on mount
  useEffect(() => {
    sendMessageToParent();
  }, []);

  const { theme, resolvedTheme } = useTheme();
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- posts the resolved theme to the Chrome extension parent frame
  useEffect(() => {
    if (resolvedTheme !== "light" && resolvedTheme !== "dark") return;
    const origin = getPanelOrigin();
    if (!origin.startsWith("chrome-extension://")) return;
    window.parent.postMessage(
      {
        type: CHROME_MESSAGE.PREFERENCES_UPDATED,
        payload: { theme: resolvedTheme, followSystem: theme === "system" },
      },
      origin
    );
  }, [theme, resolvedTheme]);
}
