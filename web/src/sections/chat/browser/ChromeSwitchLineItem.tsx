"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSwitch, LineItemButton } from "@opal/components";
import { SvgExternalLink, SvgMonitor } from "@opal/icons";
import { toast } from "@opal/layouts";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { setChromeSwitch } from "@/lib/chat/browser/api";
import {
  clearUnsavedChrome,
  useNewChatChrome,
  useUnsavedChrome,
} from "@/lib/chat/browser/chromeChoice";
import {
  useChromeBrowserState,
  useChromeInstallations,
} from "@/lib/chat/browser/hooks";
import { getExtensionContext } from "@/lib/extension/utils";
import { useSettings } from "@/lib/settings/hooks";
import { useIncognito } from "@/providers/IncognitoProvider";
import { useUser } from "@/providers/UserProvider";

const CHROME_WEB_STORE_URL =
  "https://chromewebstore.google.com/detail/onyx/dacfbnglakogghooelgjflkhjcdbemia";

// A chat's switch saves go out one at a time, also across mounts of the
// row (the menu unmounts it), so an older save cannot land last.
const switchSaves = new Map<string, Promise<void>>();

function saveInOrder(sessionId: string, on: boolean): Promise<void> {
  const save = (switchSaves.get(sessionId) ?? Promise.resolve())
    .catch(() => {})
    .then(async () => {
      await setChromeSwitch(sessionId, on);
      clearUnsavedChrome(sessionId);
    });
  switchSaves.set(sessionId, save);
  void save
    .finally(() => {
      if (switchSaves.get(sessionId) === save) switchSaves.delete(sessionId);
    })
    .catch(() => {});
  return save;
}

/**
 * The chat's "Your Chrome" switch in the Actions menu. On, the chat's browser
 * tools drive the user's own Chrome; off, the sandbox's browser. The server
 * keeps it (`use_chrome`); a chat without one yet shows what its next turn
 * takes: a Chrome grant it has, or the user's default browser. Off ends the
 * chat's access at once. Without a connected Chrome the row is grayed out and
 * shows a link to the extension instead of the switch; a switch that is on
 * stays, so it can be turned off.
 */
export default function ChromeSwitchLineItem() {
  const t = useTranslations("chat.chromeBrowser.switch");
  const settings = useSettings();
  const { incognitoEnabled } = useIncognito();
  const { user } = useUser();
  const sessionId = useChatSessionStore((store) => store.currentSessionId);
  // The side panel always uses the Chrome that it runs in
  const available =
    (settings.chrome_browser_available ?? false) &&
    !incognitoEnabled &&
    getExtensionContext().context !== "side_panel";
  const { data, mutate } = useChromeBrowserState(
    available ? sessionId : null,
    false
  );
  const { data: installations } = useChromeInstallations(available);
  const newChatChoice = useNewChatChrome((state) => state.on);
  // A choice that the chat's next message carries, which the server lacks
  const unsavedChoice = useUnsavedChrome((state) =>
    sessionId === null ? undefined : state.choices[sessionId]
  );
  // The row's own save, so the switch waits for it
  const [saving, setSaving] = useState(false);
  if (!available) return null;

  const defaultOn = user?.preferences.default_browser === "CHROME";
  const on =
    sessionId === null
      ? (newChatChoice ?? defaultOn)
      : unsavedChoice !== undefined
        ? unsavedChoice === "chrome"
        : (data?.use_chrome ?? (!!data?.grant || defaultOn));
  const notConnected =
    installations !== undefined && installations.length === 0;

  async function change(next: boolean) {
    if (sessionId === null) {
      useNewChatChrome.getState().set(next);
      return;
    }
    setSaving(true);
    try {
      await mutate(
        async () => {
          await saveInOrder(sessionId, next);
          return undefined;
        },
        {
          optimisticData: data && {
            ...data,
            use_chrome: next,
            grant: next ? data.grant : null,
          },
          populateCache: false,
          rollbackOnError: true,
          revalidate: true,
        }
      );
    } catch {
      toast.error(t("error"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <LineItemButton
      font="main-ui-action"
      title={t("title")}
      titleMaxLines={1}
      description={notConnected ? t("notConnected") : t("description")}
      descriptionMaxLines={1}
      icon={SvgMonitor}
      padding={0}
      rounding={2}
      presentational
      disabled={notConnected}
      rightChildren={
        notConnected && !on ? (
          <Button
            icon={SvgExternalLink}
            prominence="tertiary"
            size="sm"
            href={CHROME_WEB_STORE_URL}
            target="_blank"
            tooltip={t("getExtension")}
            aria-label={t("getExtension")}
          />
        ) : (
          <InputSwitch
            checked={on}
            // An open chat's switch waits for the server's state. Without a
            // connected Chrome it only shows to turn off.
            disabled={saving || (sessionId !== null && data === undefined)}
            aria-label={t("label")}
            onCheckedChange={(checked) => void change(checked)}
          />
        )
      }
    />
  );
}
