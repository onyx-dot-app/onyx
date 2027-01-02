"use client";

// Adapted from T3 Code (MIT, github.com/pingdotgg/t3code).
import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  LineItemButton,
  Text,
  type DropdownMenuItem,
  type DropdownMenuRow,
  type DropdownRowState,
  Hoverable,
} from "@opal/components";
import { cn } from "@opal/utils";
import {
  SvgAlertCircle,
  SvgBranch,
  SvgCheckCircle,
  SvgChevronDown,
  SvgChevronRight,
  SvgHandStop,
  SvgBubbleQuestion,
  SvgList,
  SvgSquare,
  SvgStopCircle,
  SvgXCircle,
} from "@opal/icons";
import type { IconFunctionComponent, IconProps } from "@opal/types";
import { formatDurationSeconds } from "@opal/time";
import {
  useChatSessionStore,
  useCurrentChatState,
} from "@/app/app/stores/useChatSessionStore";
import { useKeptPageShown } from "@opal/navigation";
import { openPublishedFileInChat } from "@/sections/chat/ChatRightPanel";
import {
  useChatSubagents,
  usePublishedFiles,
  useWaitingToolRequests,
} from "@/lib/chat/hooks";
import {
  SubagentLinksContext,
  useSubagentNavigation,
} from "@/lib/chat/subagents";
import {
  useToolRequestUi,
  type WaitingToolRequest,
} from "@/lib/chat/toolApprovals";
import { useAgent } from "@/lib/agents/hooks";
import type { RunStatus } from "@/lib/chat/types";
import type { ChatSubagent } from "@onyx-ai/shared/api";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import {
  artifactKey,
  filesSharingALabel,
  publishedFileLabel,
  publishedFilePath,
} from "@/lib/chat/publishedFiles";
import { getFileIcon } from "@/lib/utils";
import {
  useChromeActivityActions,
  useChromeBrowserState,
} from "@/lib/chat/browser/hooks";
import { useSettings } from "@/lib/settings/hooks";
import {
  ChromeActivityRow,
  ChromeMissingRow,
} from "@/sections/chat/browser/ChromeActivityRow";
import FrostedDiv from "@/refresh-components/FrostedDiv";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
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
  /** The dropdown's row state: its props go on the row's root. */
  row: DropdownRowState;
  /** Without it, the row has no Stop: a reader of a shared chat. */
  onStop?: (agentId: string) => Promise<void>;
  /** Gets the name that the row shows, for type-ahead. */
  onName: (agentId: string, name: string) => void;
}

/** The agent's name as the rows show it. */
function agentName(agent: ChatSubagent): string {
  return agent.path.replace(/^\/root\//, "");
}

/**
 * One agent, as T3 Code's lineage rows: a live agent shows how long its run
 * has worked, which hover, focus or the keyboard's highlight swaps for its
 * Stop; a finished agent shows its outcome.
 */
function AgentRow({ agent, row, onStop, onName }: AgentRowProps) {
  const t = useTranslations("chat.activity.agents");
  const finished = finishedState(agent);
  // An agent that Onyx called or that the user named shows that agent: its
  // name, also for a viewer who cannot load it, and its avatar.
  const { agent: persona } = useAgent(agent.persona_id ?? null);
  const fallbackName = agent.agent_name ?? agentName(agent);
  const calledAgent = useMemo(
    () =>
      agent.persona_id == null
        ? null
        : (persona ?? { id: agent.persona_id, name: fallbackName }),
    [agent.persona_id, persona, fallbackName]
  );
  const name = calledAgent?.name ?? agentName(agent);
  useEffect(() => onName(agent.id, name), [onName, agent.id, name]);
  const live = finished === null;
  const avatarIcon = useMemo(
    () =>
      calledAgent === null
        ? null
        : function CalledAgentIcon({ size }: IconProps) {
            return (
              <span className="relative inline-block">
                <AgentAvatar agent={calledAgent} size={size ?? 16} />
                {live && (
                  <span
                    aria-hidden
                    className="absolute -end-0.5 -inset-bs-0.5 size-1.5 rounded-full bg-status-info-05"
                  />
                )}
              </span>
            );
          },
    [calledAgent, live]
  );
  const parsed = agent.started_at ? Date.parse(agent.started_at) : NaN;
  const startedAt =
    finished === null && !Number.isNaN(parsed) ? parsed : undefined;
  const elapsedSeconds = useStreamingDuration(finished === null, startedAt);
  const interaction = row.highlighted ? "hover" : "rest";
  const item = (
    <LineItemButton
      presentational
      interaction={interaction}
      {...row.props}
      icon={
        avatarIcon ??
        (finished === null ? LiveAgentIcon : FINISHED_ICONS[finished])
      }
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
            {onStop && (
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
            )}
          </div>
        )
      }
    />
  );
  return finished === null ? (
    <Hoverable.Root group="chatActivityAgent" interaction={interaction}>
      {item}
    </Hoverable.Root>
  ) : (
    item
  );
}

interface ChatActivityProps {
  sessionId: string;
  // Lists the published files, each of which opens in the chat's output
  // panel; a page without that panel, such as the extension's, leaves them out
  showFiles?: boolean;
  isSidePanel?: boolean;
  frosted?: boolean;
  // A shared chat, for a reader: its agents only. The requests, files and
  // Chrome that the card reads otherwise are the reader's own chat's.
  shared?: boolean;
}

const NO_WAITING: WaitingToolRequest[] = [];

const NO_FILES: PublishedFile[] = [];

/**
 * The chat's activity menu, a dropdown on its header button: what waits for
 * the user, the background agents with their run time and Stop, and the
 * published files. Agents that start open it; a press outside, Escape or the
 * button closes it, and the button shows only once the chat has any of them.
 * A waiting request scrolls to its card; an agent opens in the main view, on
 * a page that shows subagents there; files open in the right panel.
 */
export default function ChatActivity({
  sessionId,
  showFiles = true,
  isSidePanel = false,
  frosted = false,
  shared = false,
}: ChatActivityProps) {
  const t = useTranslations("chat.activity");
  const format = useFormatter();
  const [open, setOpen] = useState(false);
  const ownWaiting = useWaitingToolRequests();
  // An app or browser that the agent offers waits only in the dock.
  const waiting = useMemo(
    () =>
      shared ? NO_WAITING : ownWaiting.filter((item) => item.kind !== "offer"),
    [shared, ownWaiting]
  );
  const { agents, loaded, stopAgent } = useChatSubagents(sessionId);
  const publishedFiles = usePublishedFiles("current");
  const files = showFiles && !shared ? publishedFiles : NO_FILES;
  const sharingALabel = useMemo(() => filesSharingALabel(files), [files]);
  const [showFinished, setShowFinished] = useState(false);
  const finishedAgents = agents.filter(isFinished);
  const liveAgents = agents.filter((agent) => !isFinished(agent));
  const opensAgents = useContext(SubagentLinksContext);
  const { open: openAgent } = useSubagentNavigation();
  const onStop = shared ? undefined : stopAgent;
  // The name that each row shows, once it loads its agent.
  const [shownNames, setShownNames] = useState<Record<string, string>>({});
  const onName = useCallback(
    (agentId: string, name: string) =>
      setShownNames((names) =>
        names[agentId] === name ? names : { ...names, [agentId]: name }
      ),
    []
  );
  const agentRow = (agent: ChatSubagent): DropdownMenuRow => ({
    kind: "custom",
    id: `agent-${agent.id}`,
    // Type-ahead matches the first keyword: the name that the row shows.
    keywords: [
      shownNames[agent.id] ?? agent.agent_name ?? agentName(agent),
      agentName(agent),
    ],
    // A row that opens nothing leaves the menu as it is.
    keepOpen: !opensAgents,
    onActivate: opensAgents ? () => openAgent(agent) : undefined,
    onSecondary:
      onStop && !isFinished(agent) ? () => void onStop(agent.id) : undefined,
    render: (row) => (
      <AgentRow agent={agent} row={row} onStop={onStop} onName={onName} />
    ),
  });
  // Agents that start while the chat shows open the card, once per run of
  // agents. In the first list, only runs that started just before the card
  // mounted count as new: a new chat's reply can start agents before that
  // list arrives, while a chat opened later has older runs.
  // An agent that the user named answers in the chat, so it opens nothing.
  const [mountedAt] = useState(() => Date.now());
  const opensCard = liveAgents.filter((agent) => !agent.named_by_user);
  const liveCount = loaded ? opensCard.length : null;
  const newAtLoad =
    loaded &&
    opensCard.some(
      (agent) =>
        typeof agent.started_at === "string" &&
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
  const incognito = useChatSessionStore(
    (store) => store.sessions.get(sessionId)?.incognito ?? false
  );
  const chromeAvailable =
    (useSettings().chrome_browser_available ?? false) && !incognito;
  const replying = useCurrentChatState() !== "input";
  const chrome = useChromeBrowserState(
    chromeAvailable && !shared ? sessionId : null,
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
  const chromeActions = useChromeActivityActions(sessionId, chromeEnded);
  // The menu floats outside the chat page, so a hidden page must not show it.
  const pageShown = useKeptPageShown();

  if (
    waiting.length === 0 &&
    agents.length === 0 &&
    files.length === 0 &&
    !chromeShown
  )
    return null;

  const nudge = (requestId: string) => () =>
    useToolRequestUi.getState().nudgeRequest(requestId);

  const items: DropdownMenuItem[] = [];
  if (chromeShown) {
    items.push({
      kind: "group",
      title: t("chrome.title"),
      items: [
        {
          kind: "custom",
          id: "chrome",
          keepOpen: true,
          // The keyboard stays on the menu's button, so the row's buttons
          // get their keys here: Enter shows the tab, and ArrowRight is the
          // Stop or the Turn Off. A click on the row itself must not end
          // the access, so neither of those is the row's own action.
          onActivate:
            chromeGrant &&
            chromeGrant.tabs.some((tab) => tab.id === chromeGrant.current)
              ? chromeActions.show
              : undefined,
          onSecondary: chromeGrant ? chromeActions.stop : chromeActions.turnOff,
          render: ({ highlighted, props }) => (
            <div
              {...props}
              className={cn(
                "rounded-08",
                highlighted && "bg-background-tint-02"
              )}
            >
              {chromeGrant ? (
                <ChromeActivityRow
                  grant={chromeGrant}
                  actions={chromeActions}
                />
              ) : (
                <ChromeMissingRow actions={chromeActions} />
              )}
            </div>
          ),
        },
      ],
    });
  }
  if (waiting.length > 0) {
    items.push({
      kind: "group",
      title: t("needsYou.title"),
      items: waiting.map(
        (item): DropdownMenuRow =>
          item.kind === "approval"
            ? {
                kind: "action",
                id: `approval-${item.request.approval_id}`,
                icon: SvgHandStop,
                title: t("needsYou.approval", {
                  tool: item.request.display_name,
                }),
                description: item.request.agent_name ?? undefined,
                onSelect: nudge(item.request.approval_id),
              }
            : {
                kind: "action",
                id: `question-${item.request.question_request_id}`,
                icon: SvgBubbleQuestion,
                title: t("needsYou.question"),
                description: item.request.questions[0]?.question,
                onSelect: nudge(item.request.question_request_id),
              }
      ),
    });
  }
  if (agents.length > 0) {
    items.push({
      kind: "group",
      title:
        liveAgents.length > 0
          ? t("agents.titleRunning", { count: liveAgents.length })
          : t("agents.title"),
      items: [
        ...liveAgents.map(agentRow),
        ...(finishedAgents.length > 0
          ? [
              {
                kind: "custom",
                id: "finished-agents",
                keepOpen: true,
                onActivate: () => setShowFinished((value) => !value),
                render: ({ highlighted, props }) => (
                  <LineItemButton
                    presentational
                    interaction={highlighted ? "hover" : "rest"}
                    {...props}
                    icon={showFinished ? SvgChevronDown : SvgChevronRight}
                    title={t("agents.finished")}
                    aria-expanded={showFinished}
                    rightChildren={
                      <Text font="secondary-body" color="text-03">
                        {format.number(finishedAgents.length)}
                      </Text>
                    }
                  />
                ),
              } satisfies DropdownMenuRow,
            ]
          : []),
        ...(showFinished ? finishedAgents.map(agentRow) : []),
      ],
    });
  }
  if (files.length > 0) {
    items.push({
      kind: "group",
      title: t("files.title"),
      items: files.map(
        (file): DropdownMenuRow => ({
          kind: "action",
          id: `file-${artifactKey(file)}`,
          icon: getFileIcon(file.name),
          title: sharingALabel.has(file.file_id)
            ? publishedFilePath(file)
            : publishedFileLabel(file),
          onSelect: () => openPublishedFileInChat(file),
        })
      ),
    });
  }

  const trigger = (
    <Dropdown.Trigger asChild>
      <Button
        icon={SvgList}
        prominence="tertiary"
        size="md"
        tooltip={t("trigger.label")}
        aria-label={t("trigger.label")}
      />
    </Dropdown.Trigger>
  );

  const menu = (
    <Dropdown
      open={open && pageShown}
      onOpenChange={setOpen}
      width={80}
      align="end"
    >
      {isSidePanel ? (
        <Dropdown.Anchor asChild>
          <div className="-my-3 py-3">{trigger}</div>
        </Dropdown.Anchor>
      ) : (
        trigger
      )}
      <Dropdown.Data
        label={t("trigger.label")}
        maxHeight="32rem"
        items={items}
      />
    </Dropdown>
  );

  // Mount the header group with its trigger. WebKit can keep a group hidden
  // by :has(> .relative:empty) after the button appears, leaving no anchor.
  return frosted ? (
    <FrostedDiv className="flex shrink flex-row items-center">
      {menu}
    </FrostedDiv>
  ) : (
    menu
  );
}
