"use client";

import { type ReactNode, useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import { SvgGlobe, SvgMonitor } from "@opal/icons";
import { IconLoader } from "@opal/loaders";
import { cn } from "@opal/utils";
import { stopChromeShare } from "@/lib/chat/browser/api";
import { useBrowserStream } from "@/lib/chat/browser/hooks";
import { chromeBrowserStreamUrl } from "@/lib/chat/browser/stream";
import type { ChromeBrowserState } from "@/lib/chat/browser/types";
import { BrowserPanel } from "@/sections/chat/browser/BrowserPanel";
import { useCurrentMessageTree } from "@/app/app/stores/useChatSessionStore";
import {
  readWaitingToolRequests,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import type { FetchError } from "@/lib/fetcher";
import type { SWRResponse } from "swr";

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
 * The user's own Chrome as the chat's browser (the Onyx extension). Onyx asks
 * for each site in the chat, so the panel shows a step to connect Chrome, an
 * idle note, or a view of the agent's tab with a
 * Stop pill under the page. A site that waits
 * for approval shows its card over the view.
 */
export function ChromeBrowserPanel({
  sessionId,
  chrome,
}: ChromeBrowserPanelProps) {
  const t = useTranslations("chat.chromeBrowser");
  const { data, error, mutate } = chrome;
  const [busy, setBusy] = useState(false);
  const waiting = useWaitingSiteApprovals();
  const disconnected = !data || data.installations.length === 0;

  useEffect(() => {
    if (disconnected) wakeExtension();
  }, [disconnected]);

  function retry() {
    wakeExtension();
    void mutate();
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

  if (!data && !error)
    return (
      <Section padding={4}>
        <IconLoader size={20} />
      </Section>
    );

  // A failed refresh keeps the last state, so Stop stays at hand
  if (!data)
    return (
      <Section gap={2} padding={4}>
        <IllustrationContent
          illustration={SvgMonitor}
          title={t("unavailable.title")}
          description={t("unavailable.description")}
          size="sm"
        />
        <Button prominence="secondary" onClick={retry}>
          {t("retry")}
        </Button>
      </Section>
    );

  const { grant, installations } = data;

  if (!grant && installations.length === 0)
    return (
      <Section gap={2} padding={4}>
        <IllustrationContent
          illustration={SvgMonitor}
          title={t("connect.title")}
          description={t("connect.description")}
          size="sm"
        />
        <Button prominence="secondary" onClick={retry}>
          {t("retry")}
        </Button>
      </Section>
    );

  const humanControl =
    grant?.tabs.find((tab) => tab.id === grant.current)?.controller === "human";
  const pill = grant ? (
    <UsingChromePill
      humanControl={humanControl}
      busy={busy}
      onStop={() => void stop()}
    />
  ) : null;
  // A waiting approval covers the view, so Stop moves under its cards.
  return (
    <div className="relative h-full min-h-0">
      {grant ? (
        <ChromePreview
          sessionId={sessionId}
          footer={waiting.length > 0 ? null : pill}
        />
      ) : (
        <Section gap={2} padding={4}>
          <IllustrationContent
            illustration={SvgGlobe}
            title={t("idle.title")}
            description={t("idle.description")}
            size="sm"
          />
        </Section>
      )}
      <SiteApprovals waiting={waiting} footer={pill} />
    </div>
  );
}

interface UsingChromePillProps {
  humanControl: boolean;
  busy: boolean;
  onStop: () => void;
}

/** Who drives the user's Chrome now, and the Stop that ends access. */
function UsingChromePill({ humanControl, busy, onStop }: UsingChromePillProps) {
  const t = useTranslations("chat.chromeBrowser");
  return (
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
          humanControl ? "bg-status-warning-05" : "bg-status-success-05"
        )}
      />
      <Text
        as="p"
        font="secondary-body"
        color="text-03"
        maxLines={1}
        role="status"
      >
        {humanControl ? t("using.humanControl") : t("using.title")}
      </Text>
      <Button prominence="tertiary" size="sm" disabled={busy} onClick={onStop}>
        {t("using.stop")}
      </Button>
    </Section>
  );
}

/** The read-only live view of the agent's tab in the user's Chrome. */
interface ChromePreviewProps {
  sessionId: string;
  footer: ReactNode;
}

function ChromePreview({ sessionId, footer }: ChromePreviewProps) {
  const t = useTranslations("chat.browser");
  // The page's own origin, known once the page is in the browser
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    setUrl(chromeBrowserStreamUrl(sessionId, window.location));
  }, [sessionId]);
  const stream = useBrowserStream({
    sessionId,
    active: url !== null,
    url: url ?? undefined,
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

/**
 * The chat's pending approvals for its browser tools, over the panel's view.
 * The chat's timeline shows the same cards.
 */
type WaitingSiteApproval = Extract<
  ReturnType<typeof readWaitingToolRequests>[number],
  { kind: "approval" }
>;

/** The chat's approvals that wait for its browser tools. */
function useWaitingSiteApprovals(): WaitingSiteApproval[] {
  const tree = useCurrentMessageTree();
  return useMemo(
    () =>
      tree
        ? readWaitingToolRequests(tree).flatMap((item) =>
            item.kind === "approval" &&
            item.request.tool_name.startsWith("browser_")
              ? [item]
              : []
          )
        : [],
    [tree]
  );
}

interface SiteApprovalsProps {
  waiting: WaitingSiteApproval[];
  footer: ReactNode;
}

function SiteApprovals({ waiting, footer }: SiteApprovalsProps) {
  const localStatuses = useToolRequestUi((state) => state.localStatuses);
  if (waiting.length === 0) return null;
  return (
    <div className="absolute inset-0 z-40" data-testid="chrome-site-approvals">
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
                  status: localStatuses.get(request.approval_id) ?? "pending",
                }}
              />
            ))}
          </Section>
        </div>
        {footer}
      </Section>
    </div>
  );
}
