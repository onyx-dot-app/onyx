import { useCallback, useEffect, useRef, useState } from "react";
import { Button, InputSwitch, Text } from "@opal/components";
import { SvgSettings, SvgSidebar } from "@opal/icons";
import { Section } from "@opal/layouts";
import { mount } from "@/lib/mount";
import {
  ManagedNote,
  PageHeader,
  SettingRow,
  SettingsCard,
} from "@/lib/components";
import { useManaged } from "@/lib/managed";
import { BROWSER_MESSAGES } from "../../utils/constants.js";
import {
  getUseOnyxAsDefaultNewTab,
  setUseOnyxAsDefaultNewTab,
} from "../../utils/storage.js";

type BrowserState =
  | "connected"
  | "offline"
  | "signed_out"
  | "disabled"
  | "unsupported";

interface Grant {
  expires_at: number;
  chat_title?: string;
  tabs: unknown[];
}

interface BrowserControl {
  state: BrowserState;
  grant: Grant | null;
}

const STATE_LABELS: Record<BrowserState, string> = {
  connected: "Connected",
  offline: "Offline",
  signed_out: "Sign in to Onyx",
  disabled: "Turned off",
  // Shown only while a grant remains on a server without chat browser control
  unsupported: "Not available",
};

function grantText({ state, grant }: BrowserControl): string {
  if (!grant) return "";
  const chat = `"${grant.chat_title || "a chat"}"`;
  const count = grant.tabs.length;
  if (state !== "connected")
    return `Onyx can use this Chrome for ${chat} when it connects again.`;
  if (count === 0) return `Onyx can use this Chrome for ${chat}.`;
  return `Onyx is using ${count} tab${count === 1 ? "" : "s"} for ${chat}.`;
}

function useBrowserControl(): [BrowserControl, () => Promise<void>] {
  const [control, setControl] = useState<BrowserControl>({
    state: "offline",
    grant: null,
  });
  // Only the newest read shows: an older reply can carry a grant that ended.
  const latest = useRef(0);
  const load = useCallback(async () => {
    const read = ++latest.current;
    const answer = await chrome.runtime.sendMessage({
      action: BROWSER_MESSAGES.STATE,
    });
    if (read !== latest.current) return;
    const state: BrowserState = answer?.value?.status?.state ?? "offline";
    const stored: Grant | undefined = answer?.value?.grant;
    // A grant past its end shows as none; the next check ends it.
    const grant =
      stored && stored.expires_at * 1000 > Date.now() ? stored : null;
    setControl({ state: state in STATE_LABELS ? state : "offline", grant });
  }, []);
  useEffect(() => {
    void load();
    const onChange = (changes: Record<string, unknown>, area: string) => {
      if (
        area === "session" &&
        ("onyxBrowserGrant" in changes || "onyxBrowserStatus" in changes)
      )
        void load();
    };
    chrome.storage.onChanged.addListener(onChange);
    return () => chrome.storage.onChanged.removeListener(onChange);
  }, [load]);
  // The row follows the grant while the popup is open: its end can pass.
  useEffect(() => {
    if (!control.grant) return;
    const timer = setTimeout(
      () => void load(),
      control.grant.expires_at * 1000 - Date.now() + 100
    );
    return () => clearTimeout(timer);
  }, [control.grant, load]);
  return [control, load];
}

const OPEN_PANEL_COMMAND = "openSidePanel";

/** The side panel shortcut as Chrome set it: "" when it has none, null until read. */
function usePanelShortcut(): string | null {
  const [shortcut, setShortcut] = useState<string | null>(null);
  useEffect(() => {
    void chrome.commands.getAll().then((commands) => {
      const command = commands.find((c) => c.name === OPEN_PANEL_COMMAND);
      setShortcut(command?.shortcut || "");
    });
  }, []);
  return shortcut;
}

function Popup() {
  const managed = useManaged();
  const panelShortcut = usePanelShortcut();
  const [newTab, setNewTab] = useState<boolean | null>(null);
  const [control, reloadControl] = useBrowserControl();
  // Only the newest read or edit shows: a read from before an edit is stale.
  const newTabRead = useRef(0);

  useEffect(() => {
    const read = ++newTabRead.current;
    void getUseOnyxAsDefaultNewTab().then((value) => {
      if (read === newTabRead.current) setNewTab(!!value);
    });
  }, [managed]);

  async function onNewTab(value: boolean) {
    const edit = ++newTabRead.current;
    setNewTab(value);
    const updated = await setUseOnyxAsDefaultNewTab(value);
    if (updated || edit !== newTabRead.current) return;
    const stored = !!(await getUseOnyxAsDefaultNewTab());
    if (edit === newTabRead.current) setNewTab(stored);
  }

  async function openSidePanel() {
    const [tab] = await chrome.tabs.query({
      active: true,
      currentWindow: true,
    });
    if (tab?.id === undefined) return;
    await chrome.sidePanel.open({ tabId: tab.id });
    window.close();
  }

  function openOptions() {
    void chrome.runtime.openOptionsPage();
    window.close();
  }

  async function stop() {
    await chrome.runtime.sendMessage({ action: BROWSER_MESSAGES.STOP });
    await reloadControl();
  }

  const newTabManaged = managed?.newTab !== null && managed !== null;

  return (
    <div className="w-[320px]">
      <Section
        gap={4}
        padding={4}
        justifyContent="start"
        alignItems="stretch"
        height="fit"
      >
        <PageHeader title="Onyx" />
        <SettingsCard>
          <SettingRow label="Use Onyx as new tab page" inputId="new-tab">
            <InputSwitch
              id="new-tab"
              checked={newTab ?? false}
              disabled={newTab === null || managed === null || newTabManaged}
              onCheckedChange={(value) => void onNewTab(value)}
            />
          </SettingRow>
          {newTabManaged ? <ManagedNote /> : null}
        </SettingsCard>
        {/* A server without chat browser control shows no row for it, unless
            a grant still needs its Stop button. */}
        {control.state === "unsupported" && !control.grant ? null : (
          <SettingsCard>
            <SettingRow label="Chat browser control">
              <Text font="secondary-body" color="text-03">
                {STATE_LABELS[control.state]}
              </Text>
            </SettingRow>
            {control.grant ? (
              <Section
                flexDirection="row"
                justifyContent="between"
                alignItems="center"
                gap={3}
                height="fit"
              >
                <div className="min-w-0 flex-1">
                  <Text
                    font="secondary-body"
                    color="text-04"
                    wordWrap="wrap-anywhere"
                  >
                    {grantText(control)}
                  </Text>
                </div>
                <Button
                  variant="danger"
                  prominence="secondary"
                  onClick={() => void stop()}
                >
                  Stop
                </Button>
              </Section>
            ) : null}
          </SettingsCard>
        )}
        <Section gap={1} alignItems="stretch" height="fit">
          <Section
            flexDirection="row"
            justifyContent="between"
            alignItems="center"
            height="fit"
          >
            <Button
              prominence="tertiary"
              icon={SvgSidebar}
              onClick={() => void openSidePanel()}
            >
              Open Onyx Panel
            </Button>
            {panelShortcut !== null ? (
              <Button
                prominence="tertiary"
                size="sm"
                tooltip="Change keyboard shortcuts"
                onClick={() =>
                  void chrome.tabs.create({
                    url: "chrome://extensions/shortcuts",
                  })
                }
              >
                {panelShortcut || "Set shortcut"}
              </Button>
            ) : null}
          </Section>
          <Button
            prominence="tertiary"
            icon={SvgSettings}
            onClick={openOptions}
          >
            Extension Settings
          </Button>
        </Section>
      </Section>
    </div>
  );
}

mount(<Popup />);
