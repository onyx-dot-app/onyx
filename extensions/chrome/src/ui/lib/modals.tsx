import { useSyncExternalStore } from "react";
import { createRoot } from "react-dom/client";
import { TooltipProvider } from "@radix-ui/react-tooltip";
import { BasicModalFooter, Button, Card, Modal, Text } from "@opal/components";
import { SvgAlertCircle, SvgLock } from "@opal/icons";
import { Section } from "@opal/layouts";
import {
  getOnyxDomain,
  isNewTabOverrideManaged,
  setUseOnyxAsDefaultNewTab,
} from "../../utils/storage.js";

// The panel and the new tab page are plain scripts that show these modals by
// calling the functions below, as they called error-modal.js before.

type Shown = { kind: "error"; url: string; newTabManaged: boolean } | { kind: "auth" } | null;

// Only the new tab page offers to turn the Onyx new tab off.
const ON_NEW_TAB_PAGE = location.pathname.endsWith("/newtab.html");

let shown: Shown = null;
const listeners = new Set<() => void>();
let mounted = false;

function set(next: Shown): void {
  shown = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function ensureMounted(): void {
  if (mounted) return;
  mounted = true;
  const container = document.createElement("div");
  document.body.append(container);
  createRoot(container).render(
    <TooltipProvider>
      <Modals />
    </TooltipProvider>
  );
}

function openOptions(): void {
  void chrome.runtime.openOptionsPage();
}

async function disableNewTab(): Promise<void> {
  if (!(await setUseOnyxAsDefaultNewTab(false))) return;
  await chrome.tabs.update({ url: "chrome://new-tab-page" });
}

async function signIn(): Promise<void> {
  const domain = String(await getOnyxDomain());
  await chrome.tabs.create({ url: `${domain}/auth/login`, active: true });
  const tabId = Number(new URLSearchParams(location.search).get("tabId"));
  if (tabId) await chrome.sidePanel.setOptions({ tabId, enabled: false });
}

function Modals() {
  const current = useSyncExternalStore(subscribe, () => shown);
  if (!current) return null;
  if (current.kind === "auth")
    return (
      <Modal open>
        <Modal.Content width="sm" preventAccidentalClose>
          <Modal.Header
            icon={SvgLock}
            title="Sign in to Onyx"
            description="Sign in to use Onyx here."
          />
          <Modal.Footer>
            <BasicModalFooter
              submit={<Button onClick={() => void signIn()}>Sign in</Button>}
            />
          </Modal.Footer>
        </Modal.Content>
      </Modal>
    );
  return (
    <Modal open>
      <Modal.Content width="sm" preventAccidentalClose>
        <Modal.Header
          icon={SvgAlertCircle}
          title="Onyx could not load"
          description="Check the Root Domain in the extension settings, or contact your Onyx administrator."
        />
        <Modal.Body>
          <Card color="transparent" border="solid" padding={3}>
            <Section gap={0.5} alignItems="start" height="fit">
              <Text font="secondary-body" color="text-03">
                Tried to load
              </Text>
              <Text font="secondary-mono" color="text-04" wordWrap="wrap-anywhere">
                {current.url}
              </Text>
            </Section>
          </Card>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              current.newTabManaged || !ON_NEW_TAB_PAGE ? undefined : (
                <Button prominence="secondary" onClick={() => void disableNewTab()}>
                  Turn off Onyx new tab
                </Button>
              )
            }
            submit={<Button onClick={openOptions}>Open settings</Button>}
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}

export function initErrorModal(): void {
  ensureMounted();
}

// Each show or hide of the error starts a new request: a hide cancels a show
// that still waits for the policy read.
let errorRequest = 0;

export function showErrorModal(url: string): void {
  ensureMounted();
  const request = ++errorRequest;
  void isNewTabOverrideManaged().then((managed) => {
    if (request === errorRequest)
      set({ kind: "error", url, newTabManaged: !!managed });
  });
}

export function hideErrorModal(): void {
  errorRequest += 1;
  if (shown?.kind === "error") set(null);
}

export function showAuthModal(): void {
  ensureMounted();
  set({ kind: "auth" });
}

export function hideAuthModal(): void {
  if (shown?.kind === "auth") set(null);
}
