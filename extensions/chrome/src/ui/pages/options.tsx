import { useEffect, useRef, useState } from "react";
import { Button, InputSwitch, InputTypeIn, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { mount } from "@/lib/mount";
import { ManagedNote, PageHeader, SettingRow, SettingsCard } from "@/lib/components";
import { normalizeDomain } from "@/lib/domain";
import { useManaged } from "@/lib/managed";
import { TabPage } from "@/lib/page";
import { CHROME_SPECIFIC_STORAGE_KEYS as KEYS } from "../../utils/constants.js";
import { getOnyxDomain, getUseOnyxAsDefaultNewTab } from "../../utils/storage.js";

const SAVE_DELAY_MS = 1_000;
const STATUS_MS = 5_000;

function Options() {
  const managed = useManaged();
  const [domain, setDomain] = useState("");
  const [newTab, setNewTab] = useState(false);
  const [saved, setSaved] = useState<"plain" | "newTab" | null>(null);
  const [loaded, setLoaded] = useState(false);
  const saveTimer = useRef(0);
  const pendingDomain = useRef<string | null>(null);
  const statusTimer = useRef(0);
  // Only the newest read shows, and a read does not undo a field's later edit.
  const latestRead = useRef(0);
  const domainEdits = useRef(0);
  const newTabEdits = useRef(0);

  const domainManaged = managed?.domain != null;
  const newTabManaged = managed?.newTab != null;
  // The controls wait for the policy and the first read of the settings.
  const locked = managed === null || !loaded;

  useEffect(() => {
    const read = ++latestRead.current;
    const domainEdit = domainEdits.current;
    const newTabEdit = newTabEdits.current;
    void Promise.all([getOnyxDomain(), getUseOnyxAsDefaultNewTab()]).then(([d, n]) => {
      if (read !== latestRead.current) return;
      if (domainEdit === domainEdits.current) setDomain(String(d));
      if (newTabEdit === newTabEdits.current) setNewTab(!!n);
      setLoaded(true);
    });
  }, [managed]);

  useEffect(() => {
    function onChange(changes: Record<string, chrome.storage.StorageChange>, area: string) {
      const change = changes[KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB];
      if (area !== "local" || !change || newTabManaged) return;
      newTabEdits.current += 1;
      setNewTab(!!change.newValue);
    }
    chrome.storage.onChanged.addListener(onChange);
    return () => chrome.storage.onChanged.removeListener(onChange);
  }, [newTabManaged]);

  useEffect(() => {
    function flushDomain() {
      if (pendingDomain.current === null || domainManaged) return;
      clearTimeout(saveTimer.current);
      void chrome.storage.local.set({
        [KEYS.ONYX_DOMAIN]: normalizeDomain(pendingDomain.current),
      });
      pendingDomain.current = null;
    }
    window.addEventListener("pagehide", flushDomain);
    return () => {
      window.removeEventListener("pagehide", flushDomain);
      clearTimeout(saveTimer.current);
      clearTimeout(statusTimer.current);
      pendingDomain.current = null;
    };
  }, [domainManaged]);

  function save(values: { domain?: string; newTab?: boolean }) {
    const update: Record<string, unknown> = {};
    if (values.domain !== undefined && !domainManaged)
      update[KEYS.ONYX_DOMAIN] = normalizeDomain(values.domain);
    if (values.newTab !== undefined && !newTabManaged)
      update[KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB] = values.newTab;
    void chrome.storage.local.set(update).then(() => {
      setSaved((values.newTab ?? newTab) ? "newTab" : "plain");
      clearTimeout(statusTimer.current);
      statusTimer.current = window.setTimeout(() => setSaved(null), STATUS_MS);
    });
  }

  function onDomain(value: string) {
    domainEdits.current += 1;
    setDomain(value);
    clearTimeout(saveTimer.current);
    pendingDomain.current = value;
    saveTimer.current = window.setTimeout(() => {
      pendingDomain.current = null;
      save({ domain: value });
    }, SAVE_DELAY_MS);
  }

  function onNewTab(value: boolean) {
    newTabEdits.current += 1;
    setNewTab(value);
    save({ newTab: value });
  }

  return (
    <TabPage>
      <PageHeader title="Settings" themeToggle />
      <SettingsCard title="General">
        <Section gap={1.5} alignItems="stretch" height="fit">
          <SettingRow
            label="Root Domain"
            inputId="onyx-domain"
            description="The root URL for your Onyx instance"
          />
          <InputTypeIn
            id="onyx-domain"
            value={domain}
            placeholder="https://cloud.onyx.app"
            variant={locked || domainManaged ? "disabled" : "primary"}
            onChange={(event) => onDomain(event.target.value)}
            onBlur={() => setDomain(normalizeDomain(domain))}
          />
          {domainManaged ? <ManagedNote /> : null}
        </Section>
        <SettingRow label="Use Onyx as new tab page" inputId="new-tab">
          <InputSwitch
            id="new-tab"
            checked={newTab}
            disabled={locked || newTabManaged}
            onCheckedChange={onNewTab}
          />
        </SettingRow>
        {newTabManaged ? <ManagedNote /> : null}
      </SettingsCard>
      <SettingsCard title="Search Engine">
        <SettingRow
          label="Use Onyx in the address bar"
          description="Type onyx and a space in Chrome's address bar, then type your search and press Enter. The search opens in your Onyx instance at the Root Domain above."
        />
      </SettingsCard>
      {saved ? (
        <Section flexDirection="row" justifyContent="between" alignItems="center" gap={3} height="fit">
          <Text font="secondary-body" color="text-03">
            {saved === "newTab"
              ? "Settings updated. Open a new tab to try it. Click the extension icon to open Onyx from any page."
              : "Settings updated."}
          </Text>
          {saved === "newTab" ? (
            <Button prominence="secondary" onClick={() => void chrome.tabs.create({})}>
              Open a new tab
            </Button>
          ) : null}
        </Section>
      ) : null}
    </TabPage>
  );
}

mount(<Options />);
