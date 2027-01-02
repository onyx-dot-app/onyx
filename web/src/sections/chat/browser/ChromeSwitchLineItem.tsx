"use client";

import { useAppPosition } from "@/lib/navigation/hooks";
import { useScheduledRunOfChat } from "@/lib/scheduledTasks/hooks";
import { useEffect, useImperativeHandle, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputSwitch,
  LineItemButton,
  type DropdownRowState,
} from "@opal/components";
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
import { noProp } from "@/lib/utils";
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

/** Whether the Actions menu shows the "Your Chrome" switch. */
export function useChromeSwitchAvailable(): boolean {
  const settings = useSettings();
  const { incognitoEnabled } = useIncognito();
  // An automation run's chat always uses the sandbox browser. The row stays
  // hidden until the run lookup says the chat is not a run's.
  const appPosition = useAppPosition();
  const chatId = appPosition.chat();
  const { data: run, isLoading } = useScheduledRunOfChat(chatId);
  const runChat =
    appPosition.scheduledRunTask() !== null || run != null || isLoading;
  // The side panel always uses the Chrome that it runs in
  return (
    (settings.chrome_browser_available ?? false) &&
    !incognitoEnabled &&
    !runChat &&
    getExtensionContext().context !== "side_panel"
  );
}

export interface ChromeSwitchHandle {
  /** Flips the switch, when it can change. */
  toggle: () => void;
}

export interface ChromeSwitchLineItemProps {
  /** The dropdown's row state, when the switch is a row of a dropdown. The
   *  row is the control then: a click or Enter on it calls `toggle`. */
  row?: DropdownRowState;
  ref?: React.Ref<ChromeSwitchHandle>;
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
export default function ChromeSwitchLineItem({
  row,
  ref,
}: ChromeSwitchLineItemProps) {
  const t = useTranslations("chat.chromeBrowser.switch");
  const { user } = useUser();
  const sessionId = useChatSessionStore((store) => store.currentSessionId);
  const available = useChromeSwitchAvailable();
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

  const showsLink = notConnected && !on;
  // An open chat's switch waits for the server's state. Without a connected
  // Chrome it only shows to turn off.
  const switchDisabled = saving || (sessionId !== null && data === undefined);
  // The handle is the same object for the row's life, so its owner can keep
  // it in state. It calls the toggle of the latest render.
  const toggle = useRef(() => {});
  useEffect(() => {
    toggle.current = () => {
      if (available && !showsLink && !switchDisabled) void change(!on);
    };
  });
  useImperativeHandle(ref, () => ({ toggle: () => toggle.current() }), []);
  if (!available) return null;

  return (
    <LineItemButton
      font="main-ui-action"
      interaction={row?.highlighted ? "hover" : undefined}
      title={t("title")}
      titleMaxLines={1}
      description={notConnected ? t("notConnected") : t("description")}
      descriptionMaxLines={1}
      icon={SvgMonitor}
      padding={0}
      rounding={2}
      presentational
      // A row of a dropdown is the control, so it stays active while it
      // has a switch: an on switch can go off with no connected Chrome.
      disabled={row ? showsLink : notConnected}
      rightChildren={
        showsLink ? (
          <Button
            icon={SvgExternalLink}
            prominence="tertiary"
            size="sm"
            href={CHROME_WEB_STORE_URL}
            target="_blank"
            tooltip={t("getExtension")}
            aria-label={t("getExtension")}
            onClick={noProp()}
          />
        ) : (
          // In a dropdown the row is the control, so the switch only shows
          // the state and takes no pointer of its own.
          <div inert={row !== undefined}>
            <InputSwitch
              checked={on}
              disabled={switchDisabled}
              aria-label={t("label")}
              onCheckedChange={(checked) => void change(checked)}
            />
          </div>
        )
      }
      {...row?.props}
      // The switch is inert in a dropdown, so the row has its state.
      {...(row && !showsLink
        ? { role: "menuitemcheckbox", "aria-checked": on }
        : undefined)}
    />
  );
}
