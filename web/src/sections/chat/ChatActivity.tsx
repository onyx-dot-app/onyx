"use client";

// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).
import { useContext, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useFormatter, useTranslations } from "next-intl";
import { Button, LineItemButton, Text } from "@opal/components";
import { Hoverable } from "@opal/core";
import { Section } from "@opal/layouts";
import {
  SvgActivity,
  SvgAlertCircle,
  SvgBranch,
  SvgCheckCircle,
  SvgChevronDown,
  SvgChevronRight,
  SvgHelpCircle,
  SvgSquare,
  SvgStopCircle,
  SvgXCircle,
} from "@opal/icons";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { formatDurationSeconds } from "@opal/time";
import {
  useChatSessionStore,
  useCurrentChatState,
  useCurrentMessageTree,
  useRightPanelShown,
} from "@/app/app/stores/useChatSessionStore";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import { useKeptPageShown } from "@opal/navigation";
import { openPublishedFileInChat } from "@/sections/chat/ChatRightPanel";
import {
  useChatGoal,
  useChatSubagents,
  usePublishedFiles,
} from "@/lib/chat/hooks";
import {
  SubagentLinksContext,
  useSubagentNavigation,
} from "@/lib/chat/subagents";
import {
  readWaitingToolRequests,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";
import type { ChatSubagent, RunStatus } from "@/lib/chat/types";
import ChecklistSteps from "@/sections/chat/ChecklistSteps";
import { latestChecklist } from "@onyx-ai/shared/utils";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import {
  artifactKey,
  filesSharingALabel,
  publishedFileLabel,
  publishedFilePath,
} from "@/lib/chat/publishedFiles";
import { getFileIcon } from "@/lib/utils";
import { useChromeBrowserState } from "@/lib/chat/browser/hooks";
import { useSettings } from "@/lib/settings/hooks";
import {
  ChromeActivityRow,
  ChromeMissingRow,
} from "@/sections/chat/browser/ChromeActivityRow";
import { useStreamingDuration } from "@/lib/timeline/useStreamingDuration";

/** A live agent: the agent glyph with a small blue dot, as T3 Code's. */
function LiveAgentIcon(props: IconProps) {
  return (
    <span className="relative inline-block">
      <SvgBranch {...props} />
      <span
        aria-hidden
        className="absolute -end-0.5 -top-0.5 size-1.5 rounded-full bg-status-info-05"
      />
    </span>
  );
}

function FilledSquare(props: IconProps) {
  return <SvgSquare {...props} fill="currentColor" />;
}

type FinishedState = Exclude<RunStatus, "running" | "suspended"> | "stopped";

const FINISHED_ICONS = {
  complete: SvgCheckCircle,
  limit: SvgAlertCircle,
  cancelled: SvgStopCircle,
  stopped: SvgStopCircle,
  error: SvgXCircle,
} satisfies Record<FinishedState, IconFunctionComponent>;

/** The agent's finished state, or null while it runs or starts. */
function finishedState(agent: ChatSubagent): FinishedState | null {
  if (agent.stopped_by_user) return "stopped";
  if (
    agent.status === null ||
    agent.status === "running" ||
    agent.status === "suspended"
  )
    return null;
  return agent.status;
}

function isFinished(agent: ChatSubagent): boolean {
  return finishedState(agent) !== null;
}

// A row's run counts as new when it started this long before the card mounted
const NEW_RUN_WINDOW_MS = 10_000;

interface AgentRowProps {
  agent: ChatSubagent;
  onStop: (agentId: string) => Promise<void>;
}

/**
 * One agent, as T3 Code's lineage rows: a live agent shows how long its run
 * has worked, which hover or focus swaps for its Stop; a finished agent shows
 * its outcome. The row opens the agent in the main view, on a page that
 * shows subagents there.
 */
function AgentRow({ agent, onStop }: AgentRowProps) {
  const t = useTranslations("chat.activity.agents");
  const opens = useContext(SubagentLinksContext);
  const { open } = useSubagentNavigation();
  const finished = finishedState(agent);
  const name = agent.path.replace(/^\/root\//, "");
  const parsed = agent.started_at ? Date.parse(agent.started_at) : NaN;
  const startedAt =
    finished === null && !Number.isNaN(parsed) ? parsed : undefined;
  const elapsedSeconds = useStreamingDuration(finished === null, startedAt);
  const row = (
    <LineItemButton
      presentational={!opens}
      onClick={opens ? () => open(agent) : undefined}
      icon={finished === null ? LiveAgentIcon : FINISHED_ICONS[finished]}
      title={name}
      titleMaxLines={1}
      rightChildren={
        finished !== null ? (
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {t(`status.${finished}`)}
          </Text>
        ) : (
          // The Stop sits over the time, so it stays in the tab order while
          // hidden; on a touch screen it shows in place of the time
          <div className="relative min-w-6">
            <Hoverable.Item group="chatActivityAgent" variant="appear-on-rest">
              <div className="text-end no-hover:invisible">
                {startedAt !== undefined && (
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="whitespace-nowrap"
                  >
                    {/* The server's clock can run ahead of the browser's */}
                    {formatDurationSeconds(Math.max(1, elapsedSeconds))}
                  </Text>
                )}
              </div>
            </Hoverable.Item>
            <div className="absolute end-0 top-1/2 -translate-y-1/2">
              <Hoverable.Item
                group="chatActivityAgent"
                variant="appear-on-hover"
              >
                <Button
                  icon={FilledSquare}
                  variant="danger"
                  prominence="tertiary"
                  size="xs"
                  tooltip={t("stopTooltip")}
                  aria-label={t("stop", { name })}
                  onClick={(event) => {
                    event.stopPropagation();
                    void onStop(agent.id);
                  }}
                />
              </Hoverable.Item>
            </div>
          </div>
        )
      }
    />
  );
  return finished === null ? (
    <Hoverable.Root group="chatActivityAgent">{row}</Hoverable.Root>
  ) : (
    row
  );
}

interface ChatActivityProps {
  sessionId: string;
  // Lists the published files, each of which opens in the chat's output
  // panel; a page without that panel, such as the extension's, leaves them out
  showFiles?: boolean;
  incognito?: boolean;
}

/**
 * The chat's activity card, toggled from its header: what waits for the user,
 * the background agents with their run time and Stop, and the published
 * files. Agents that start open it; it stays open until its header button
 * closes it, and shows only once the chat has any of them. A waiting request
 * scrolls to its card; files open in the right panel. The card pins to the
 * chat region's top end, under its header, so the header's buttons stay in
 * place. With no output panel open and a workspace at least 60rem wide (a
 * 1280px screen beside the rail and sidebar), the chat's content narrows for
 * it; otherwise it floats over the chat's end.
 */
export default function ChatActivity({
  sessionId,
  showFiles = true,
  incognito: privateMode = false,
}: ChatActivityProps) {
  const t = useTranslations("chat.activity");
  const format = useFormatter();
  const [open, setOpen] = useState(false);
  const tree = useCurrentMessageTree();
  const privateSession = useChatSessionStore(
    (store) => store.sessions.get(sessionId)?.incognito ?? false
  );
  const incognito = privateMode || privateSession;
  const ownerSession = incognito ? null : sessionId;
  const { goal, controlGoal, saving } = useChatGoal(ownerSession);
  const branch = useMemo(
    () => (tree ? getLatestMessageChain(tree) : []),
    [tree]
  );
  const checklist = useMemo(
    () => latestChecklist(branch.at(-1), goal),
    [branch, goal]
  );
  // Requests that this client already decided or answered leave at once, as
  // their cards do, before the server's resolution arrives
  const localStatuses = useToolRequestUi((state) => state.localStatuses);
  const localAnswers = useToolRequestUi((state) => state.localAnswers);
  const waiting = useMemo(
    () =>
      (tree && !incognito ? readWaitingToolRequests(tree, branch) : []).filter(
        (item) =>
          item.kind === "approval"
            ? (localStatuses.get(item.request.approval_id) ?? "pending") ===
              "pending"
            : (localAnswers.get(item.request.question_request_id)?.kind ??
                "pending") === "pending"
      ),
    [tree, branch, incognito, localStatuses, localAnswers]
  );
  const { agents, loaded, stopAgent } = useChatSubagents(ownerSession);
  const files = usePublishedFiles(showFiles && !incognito ? "current" : null);
  const sharingALabel = useMemo(() => filesSharingALabel(files), [files]);
  const [showFinished, setShowFinished] = useState(false);
  const finishedAgents = agents.filter(isFinished);
  const liveAgents = agents.filter((agent) => !isFinished(agent));
  const agentRow = (agent: ChatSubagent) => (
    <AgentRow key={agent.id} agent={agent} onStop={stopAgent} />
  );
  // Agents that start while the chat shows open the card, once per run of
  // agents. In the first list, only runs that started just before the card
  // mounted count as new: a new chat's reply can start agents before that
  // list arrives, while a chat opened later has older runs.
  const [mountedAt] = useState(() => Date.now());
  const liveCount = loaded ? liveAgents.length : null;
  const newAtLoad =
    loaded &&
    liveAgents.some(
      (agent) =>
        agent.started_at !== null &&
        Date.parse(agent.started_at) > mountedAt - NEW_RUN_WINDOW_MS
    );
  const previousLiveCount = useRef<number | null>(null);
  useEffect(() => {
    if (liveCount === null) return;
    const previous = previousLiveCount.current;
    if ((previous === null ? newAtLoad : previous === 0) && liveCount > 0)
      setOpen(true);
    previousLiveCount.current = liveCount;
  }, [liveCount, newAtLoad]);
  // The chat's use of the user's Chrome; a turn binds Chrome as it starts,
  // so the card reads it again while a reply runs
  // An incognito chat cannot use Chrome
  const chromeAvailable =
    (useSettings().chrome_browser_available ?? false) && !incognito;
  const replying = useCurrentChatState() !== "input";
  const chrome = useChromeBrowserState(
    chromeAvailable ? sessionId : null,
    replying
  );
  // A refusal (4xx other than 429) ends the access; a transient failure
  // keeps the last grant
  const chromeStatus = chrome.error?.status ?? 0;
  const chromeRefused =
    chromeStatus >= 400 && chromeStatus < 500 && chromeStatus !== 429;
  const chromeGrant = chromeRefused ? null : (chrome.data?.grant ?? null);
  // The chat's "Your Chrome" switch is on, but no Chrome is connected
  const chromeMissing =
    !chromeGrant &&
    chrome.data?.use_chrome === true &&
    chrome.data.installations.length === 0;
  const chromeShown = !!chromeGrant || chromeMissing;
  // Chrome access, or a missing Chrome, that shows up opens the card; so
  // does one in the first read during a reply, as a new chat binds Chrome
  // before that read.
  const hadChrome = useRef<boolean | null>(null);
  useEffect(() => {
    if (chrome.data === undefined) return;
    const before = hadChrome.current;
    if (chromeShown && (before === false || (before === null && replying)))
      setOpen(true);
    hadChrome.current = chromeShown;
  }, [chrome.data, chromeShown, replying]);
  // A reply that ends before the first poll can leave a new grant unread:
  // read once more when it ends.
  const wasReplying = useRef(replying);
  const refreshChrome = chrome.mutate;
  useEffect(() => {
    if (wasReplying.current && !replying) void refreshChrome();
    wasReplying.current = replying;
  }, [replying, refreshChrome]);
  // Stop and Turn Off end the access: the row goes at once, even when the
  // next read fails.
  const chromeEnded = async () => {
    await chrome.mutate(
      (current) => current && { ...current, grant: null, use_chrome: false }
    );
  };
  const activitySlot = useContext(AppWorkspaceElementsContext)?.activitySlot;
  const docked = !useRightPanelShown();
  // The slot is outside the chat page, so a hidden page must not fill it.
  const pageShown = useKeptPageShown();

  if (
    waiting.length === 0 &&
    !goal &&
    checklist.length === 0 &&
    agents.length === 0 &&
    files.length === 0 &&
    !chromeShown
  )
    return null;

  const nudge = (requestId: string) => () =>
    useToolRequestUi.getState().nudgeRequest(requestId);
  return (
    <>
      <Button
        icon={
          waiting.length > 0 || goal?.status === "blocked"
            ? SvgAlertCircle
            : SvgActivity
        }
        aria-description={
          waiting.length > 0
            ? t("needsYou.title")
            : goal
              ? t("goal.title", { status: t(`goal.${goal.status}`) })
              : undefined
        }
        prominence={
          goal?.status === "active" || waiting.length > 0
            ? "secondary"
            : "tertiary"
        }
        tooltip={t("trigger.label")}
        aria-label={t("trigger.label")}
        aria-expanded={open}
        aria-controls="chat-activity"
        onClick={() => setOpen((value) => !value)}
      />
      {open &&
        pageShown &&
        activitySlot &&
        createPortal(
          <div
            id="chat-activity"
            role="region"
            aria-label={t("trigger.label")}
            // Docked, it marks the workspace so the chat's content and
            // footer make room for it (`AppChrome`)
            data-activity-docked={docked ? "" : undefined}
            className="absolute end-3 top-14 z-30 max-h-[calc(100%-4.25rem)] w-80 max-w-[calc(100%-1.5rem)] overflow-y-auto rounded-12 border border-border-01 bg-background-neutral-00 p-2 shadow-box"
          >
            <Section gap={0.75} alignItems="stretch" height="auto">
              {chromeShown && (
                <Section gap={0.5} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-action" color="text-03">
                    {t("chrome.title")}
                  </Text>
                  {chromeGrant ? (
                    <ChromeActivityRow
                      sessionId={sessionId}
                      grant={chromeGrant}
                      onChange={chromeEnded}
                    />
                  ) : (
                    <ChromeMissingRow
                      sessionId={sessionId}
                      onChange={chromeEnded}
                    />
                  )}
                </Section>
              )}
              {waiting.length > 0 && (
                <Section gap={0.5} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-action" color="text-03">
                    {t("needsYou.title")}
                  </Text>
                  {waiting.map((item) =>
                    item.kind === "approval" ? (
                      <LineItemButton
                        key={item.request.approval_id}
                        icon={SvgAlertCircle}
                        title={t("needsYou.approval", {
                          tool: item.request.display_name,
                        })}
                        description={item.request.agent_name ?? undefined}
                        onClick={nudge(item.request.approval_id)}
                      />
                    ) : (
                      <LineItemButton
                        key={item.request.question_request_id}
                        icon={SvgHelpCircle}
                        title={t("needsYou.question")}
                        description={item.request.questions[0]?.question}
                        onClick={nudge(item.request.question_request_id)}
                      />
                    )
                  )}
                </Section>
              )}
              {goal && (
                <Section gap={0.5} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-action" color="text-03">
                    {t("goal.title", { status: t(`goal.${goal.status}`) })}
                  </Text>
                  <Text as="p">{goal.objective}</Text>
                  <details>
                    <summary className="cursor-pointer">
                      {t("goal.details")}
                    </summary>
                    {goal.reason && <Text as="p">{goal.reason}</Text>}
                    {goal.evidence.map((entry, index) => (
                      <Text as="p" key={index}>
                        {entry}
                      </Text>
                    ))}
                    <Text as="p" color="text-03" font="secondary-body">
                      {t("goal.usage", {
                        used: goal.tokens_used,
                        budget: goal.token_budget,
                      })}
                    </Text>
                  </details>
                  <Section
                    flexDirection="row"
                    height="auto"
                    justifyContent="start"
                    gap={0.25}
                  >
                    {goal.status === "active" && (
                      <Button
                        size="sm"
                        prominence="secondary"
                        disabled={saving}
                        onClick={() => void controlGoal("pause")}
                      >
                        {t("goal.pause")}
                      </Button>
                    )}
                    {(goal.status === "paused" || goal.status === "blocked") &&
                      goal.tokens_used < goal.token_budget && (
                        <Button
                          size="sm"
                          prominence="secondary"
                          disabled={saving}
                          onClick={() => void controlGoal("resume")}
                        >
                          {t("goal.resume")}
                        </Button>
                      )}
                    <Button
                      size="sm"
                      prominence="tertiary"
                      disabled={saving}
                      onClick={() => void controlGoal("clear")}
                    >
                      {t("goal.clear")}
                    </Button>
                  </Section>
                </Section>
              )}
              {checklist.length > 0 && (
                <details>
                  <summary className="cursor-pointer">
                    {t("checklist.progress", {
                      completed: checklist.filter(
                        (step) => step.status === "completed"
                      ).length,
                      total: checklist.length,
                    })}
                  </summary>
                  <ChecklistSteps steps={checklist} />
                </details>
              )}
              {agents.length > 0 && (
                <Section gap={0.5} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-action" color="text-03">
                    {liveAgents.length > 0
                      ? t("agents.titleRunning", { count: liveAgents.length })
                      : t("agents.title")}
                  </Text>
                  {liveAgents.map(agentRow)}
                  {finishedAgents.length > 0 && (
                    <LineItemButton
                      icon={showFinished ? SvgChevronDown : SvgChevronRight}
                      title={t("agents.finished")}
                      aria-expanded={showFinished}
                      rightChildren={
                        <Text font="secondary-body" color="text-03">
                          {format.number(finishedAgents.length)}
                        </Text>
                      }
                      onClick={() => setShowFinished((value) => !value)}
                    />
                  )}
                  {showFinished && finishedAgents.map(agentRow)}
                </Section>
              )}
              {files.length > 0 && (
                <Section gap={0.5} alignItems="stretch" height="auto">
                  <Text as="p" font="secondary-action" color="text-03">
                    {t("files.title")}
                  </Text>
                  {files.map((file) => (
                    <LineItemButton
                      key={artifactKey(file)}
                      icon={getFileIcon(file.name)}
                      title={
                        sharingALabel.has(file.file_id)
                          ? publishedFilePath(file)
                          : publishedFileLabel(file)
                      }
                      titleMaxLines={1}
                      onClick={() => openPublishedFileInChat(file)}
                    />
                  ))}
                </Section>
              )}
            </Section>
          </div>,
          activitySlot
        )}
    </>
  );
}
