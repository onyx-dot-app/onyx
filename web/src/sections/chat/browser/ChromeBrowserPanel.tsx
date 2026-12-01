"use client";

import { type ReactNode, useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import type { SWRResponse } from "swr";
import { Button, Text } from "@opal/components";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import { SvgGlobe, SvgMonitor } from "@opal/icons";
import { IconLoader } from "@opal/loaders";
import { cn } from "@opal/utils";
import { stopChromeShare } from "@/lib/chat/browser/api";
import {
  useBrowserStream,
  useWaitingSiteApprovals,
} from "@/lib/chat/browser/hooks";
import type { ChromeBrowserState } from "@/lib/chat/browser/types";
import type { FetchError } from "@/lib/fetcher";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import { BrowserPanel } from "@/sections/chat/browser/BrowserPanel";

// The extension's content script on Onyx pages takes this and connects
// at once (extensions/chrome/src/utils/onyx-page-bridge.js).
function wakeExtension() {
  window.postMessage({ type: "onyx:browser-wake" }, window.origin);
}

interface ChromeBrowserPanelProps {
  sessionId: string;
  // The chat's Chrome state; the right panel fetches it
  chrome: SWRResponse<ChromeBrowserState, FetchError>;
}

/**
 * The user's own Chrome as the chat's browser (the Onyx extension): a step to
 * connect Chrome, an idle note, a read-only view of the agent's tab, or a note
 * while that tab is in the background. Waiting site approvals cover the view.
 */
export function ChromeBrowserPanel({
  sessionId,
  chrome: { data, error, mutate },
}: ChromeBrowserPanelProps) {
  const t = useTranslations("chat.chromeBrowser");
  const [busy, setBusy] = useState(false);
  const waiting = useWaitingSiteApprovals();
  const localStatuses = useToolRequestUi((state) => state.localStatuses);
  const disconnected = !data || data.installations.length === 0;

  useEffect(() => {
    if (disconnected) wakeExtension();
  }, [disconnected]);

  if (!data && !error)
    return (
      <Section padding={4}>
        <IconLoader size={20} />
      </Section>
    );

  // A failed refresh keeps the last state, so Stop stays at hand
  if (!data || (!data.grant && disconnected)) {
    const step = data ? "connect" : "unavailable";
    return (
      <Section gap={2} padding={4}>
        <IllustrationContent
          illustration={SvgMonitor}
          title={t(`${step}.title`)}
          description={t(`${step}.description`)}
          size="sm"
        />
        <Button
          prominence="secondary"
          onClick={() => {
            wakeExtension();
            void mutate();
          }}
        >
          {t("retry")}
        </Button>
      </Section>
    );
  }

  async function stop() {
    setBusy(true);
    try {
      await stopChromeShare(sessionId);
      await mutate();
    } catch {
      toast.error(t("error"));
    } finally {
      setBusy(false);
    }
  }

  const { grant } = data;
  const currentTab = grant?.tabs.find((tab) => tab.id === grant.current);
  const human = currentTab?.controller === "human";
  // Who drives Chrome now, and the Stop that ends access
  const pill = grant && (
    <Section
      flexDirection="row"
      width="fit"
      height="fit"
      gap={0.5}
      className="rounded-full bg-background-neutral-00 shadow-01"
    >
      <span
        aria-hidden
        className={cn(
          "ms-3 me-0.5 size-1.5 shrink-0 rounded-full",
          human ? "bg-status-warning-05" : "bg-status-success-05"
        )}
      />
      <Text
        as="p"
        font="secondary-body"
        color="text-03"
        maxLines={1}
        role="status"
      >
        {human ? t("using.humanControl") : t("using.title")}
      </Text>
      <Button
        prominence="tertiary"
        size="sm"
        disabled={busy}
        onClick={() => void stop()}
      >
        {t("using.stop")}
      </Button>
    </Section>
  );
  // A waiting approval covers the view, so Stop moves under its cards
  const footer = waiting.length > 0 ? null : pill;
  // Chrome does not paint a background tab, so it has no preview
  const note = grant ? "background" : "idle";
  return (
    <div className="relative h-full min-h-0">
      {grant && !currentTab?.background ? (
        <ChromePreview sessionId={sessionId} footer={footer} />
      ) : (
        <Section gap={2} padding={4}>
          <IllustrationContent
            illustration={SvgGlobe}
            title={t(`${note}.title`)}
            description={t(`${note}.description`)}
            size="sm"
          />
          {footer}
        </Section>
      )}
      {waiting.length > 0 && (
        <div
          className="absolute inset-0 z-40"
          data-testid="chrome-site-approvals"
        >
          <div className="absolute inset-0 bg-background-neutral-00 opacity-80" />
          <Section
            height="full"
            justifyContent="end"
            alignItems="center"
            gap={0.75}
            padding={1}
            className="relative"
          >
            <div className="min-h-0 w-full max-w-[28rem] overflow-y-auto">
              <Section gap={0.75} alignItems="stretch" height="auto">
                {waiting.map(({ turnIndex, request }) => (
                  <ToolApprovalCard
                    key={request.approval_id}
                    approval={{
                      turnIndex,
                      request,
                      status:
                        localStatuses.get(request.approval_id) ?? "pending",
                    }}
                  />
                ))}
              </Section>
            </div>
            {pill}
          </Section>
        </div>
      )}
    </div>
  );
}

interface ChromePreviewProps {
  sessionId: string;
  footer: ReactNode;
}

/** The read-only live view of the agent's tab in the user's Chrome. */
function ChromePreview({ sessionId, footer }: ChromePreviewProps) {
  const t = useTranslations("chat.browser");
  const stream = useBrowserStream({
    sessionId,
    active: true,
    chrome: true,
    onDownload: () => {},
    onError: (message) => toast.error(t("error"), { description: message }),
  });
  return (
    <BrowserPanel
      sessionId={sessionId}
      stream={stream}
      readOnly
      footer={footer}
    />
  );
}
