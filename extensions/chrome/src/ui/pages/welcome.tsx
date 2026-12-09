import { useEffect, useState } from "react";
import { Button, InputSwitch, InputTypeIn, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { mount } from "@/lib/mount";
import { ManagedNote, PageHeader, SettingRow, SettingsCard } from "@/lib/components";
import { isValidDomain, normalizeDomain } from "@/lib/domain";
import { useManaged } from "@/lib/managed";
import { TabPage } from "@/lib/page";
import { CHROME_SPECIFIC_STORAGE_KEYS as KEYS } from "../../utils/constants.js";

function StepDots({ step }: { step: 1 | 2 }) {
  return (
    <Section flexDirection="row" gap={1.5} justifyContent="start" height="fit" width="fit">
      {[1, 2].map((dot) => (
        <span
          key={dot}
          aria-hidden="true"
          className={`h-1.5 rounded-full transition-all ${
            dot === step ? "w-6 bg-theme-primary-05" : "w-1.5 bg-border-02"
          }`}
        />
      ))}
    </Section>
  );
}

function Welcome() {
  const managed = useManaged();
  const [step, setStep] = useState<1 | 2>(1);
  const [localDomain, setDomain] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [localNewTab, setNewTab] = useState<boolean | null>(null);

  useEffect(() => {
    void chrome.storage.local
      .get({ [KEYS.ONYX_DOMAIN]: "", [KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB]: true })
      .then((stored) => {
        const value = stored[KEYS.ONYX_DOMAIN];
        // A value that the user typed meanwhile stays.
        if (typeof value === "string" && value)
          setDomain((current) => current || value);
        const storedNewTab = stored[KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB] !== false;
        setNewTab((current) => current ?? storedNewTab);
      });
  }, []);

  // Controls that policy sets show its value; the others show the user's.
  const domainManaged = managed?.domain != null;
  const newTabManaged = managed?.newTab != null;
  const domain =
    managed?.domain != null ? normalizeDomain(managed.domain) : localDomain;
  const newTab = managed?.newTab ?? localNewTab ?? true;

  function onContinue() {
    const value = domain.trim();
    if (value && !isValidDomain(value)) {
      setInvalid(true);
      return;
    }
    setInvalid(false);
    setStep(2);
  }

  async function onFinish() {
    const values: Record<string, unknown> = { [KEYS.ONBOARDING_COMPLETE]: true };
    if (!domainManaged) values[KEYS.ONYX_DOMAIN] = normalizeDomain(domain);
    if (!newTabManaged) values[KEYS.USE_ONYX_AS_DEFAULT_NEW_TAB] = newTab;
    await chrome.storage.local.set(values);
    if (newTab) await chrome.tabs.create({});
    window.close();
  }

  return (
    <TabPage>
      <PageHeader title="Onyx" themeToggle />
      <StepDots step={step} />
      {step === 1 ? (
        <Section gap={4} alignItems="stretch" height="fit">
          <Section gap={1} alignItems="start" height="fit">
            <Text font="heading-section" color="text-05">
              Welcome to Onyx
            </Text>
            <Text font="main-ui-body" color="text-03">
              Enter the URL of your Onyx instance to get started.
            </Text>
          </Section>
          <SettingsCard>
            <Section gap={1.5} alignItems="stretch" height="fit">
              <SettingRow label="Root Domain" inputId="onyx-domain" />
              <InputTypeIn
                id="onyx-domain"
                value={domain}
                placeholder="https://cloud.onyx.app"
                variant={domainManaged ? "disabled" : invalid ? "error" : "primary"}
                autoFocus
                onChange={(event) => {
                  setDomain(event.target.value);
                  setInvalid(false);
                }}
                onBlur={() => {
                  if (domain.trim()) setDomain(normalizeDomain(domain));
                }}
                onKeyDown={(event) => {
                  if (event.key === "Enter") onContinue();
                }}
              />
              {invalid ? (
                <Text font="secondary-body" color="status-error-05">
                  Enter a full URL, such as https://cloud.onyx.app.
                </Text>
              ) : null}
              {domainManaged ? <ManagedNote /> : null}
            </Section>
          </SettingsCard>
          <Section flexDirection="row" justifyContent="end" height="fit">
            <Button onClick={onContinue}>Continue</Button>
          </Section>
        </Section>
      ) : (
        <Section gap={4} alignItems="stretch" height="fit">
          <Section gap={1} alignItems="start" height="fit">
            <Text font="heading-section" color="text-05">
              Customize your experience
            </Text>
            <Text font="main-ui-body" color="text-03">
              Set Onyx as your new tab page for quick access to your assistant.
            </Text>
          </Section>
          <SettingsCard>
            <SettingRow
              label="Use Onyx as new tab page"
              inputId="new-tab"
              description="Open Onyx every time you open a new tab"
            >
              <InputSwitch
                id="new-tab"
                checked={newTab}
                disabled={newTabManaged}
                onCheckedChange={setNewTab}
              />
            </SettingRow>
            {newTabManaged ? <ManagedNote /> : null}
          </SettingsCard>
          <Section flexDirection="row" justifyContent="end" gap={2} height="fit">
            <Button prominence="secondary" onClick={() => setStep(1)}>
              Back
            </Button>
            <Button onClick={() => void onFinish()}>Get Started</Button>
          </Section>
        </Section>
      )}
    </TabPage>
  );
}

mount(<Welcome />);
