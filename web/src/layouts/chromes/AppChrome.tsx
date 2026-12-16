"use client";

import { useTranslations } from "next-intl";
import {
  memo,
  useCallback,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import AppPage from "@/views/AppPage";
import SharedAppPageLoader from "@/views/SharedAppPageLoader";
import {
  RootLayout,
  RootLayoutRightPanelSlotContext,
  Section,
} from "@opal/layouts";
import { cn, copyText, markdown } from "@opal/utils";
import { INTERACTIVE_SELECTOR } from "@/lib/utils";
import { useAppBackground } from "@/providers/AppBackgroundProvider";
import { useTheme } from "next-themes";
import useBrowserInfo from "@/hooks/useBrowserInfo";
import ShareChatSessionModal from "@/sections/modals/ShareChatSessionModal";
import { useProjectsContext } from "@/lib/projects/providers";
import useChatSessions from "@/hooks/useChatSessions";
import { showErrorNotification } from "@/lib/sidebar/utils";
import { endIncognitoSession } from "@/app/app/services/lib";
import { useChatExportMenu, useChatSubagents } from "@/lib/chat/hooks";
import { subagentName, useSubagentNavigation } from "@/lib/chat/subagents";
import ChatActivity from "@/sections/chat/ChatActivity";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import FrostedDiv from "@/refresh-components/FrostedDiv";
import {
  Button,
  Dropdown,
  SelectButton,
  Text,
  useCreateModal,
} from "@opal/components";
import { toast, useSidebarState } from "@opal/layouts";
import useScreenSize from "@/hooks/useScreenSize";
import {
  SvgBubbleText,
  SvgEyeOff,
  SvgSearchMenu,
  SvgLink,
  SvgShare,
  SvgSidebar,
  SvgX,
} from "@opal/icons";
import { useIsSearchModeAvailable, useSettings } from "@/lib/settings/hooks";
import type { AppMode } from "@/providers/QueryControllerProvider";
import { useAppDocumentTitle, useCustomFooterContent } from "@/lib/app/hooks";
import {
  getNewSessionNavigation,
  useAppPosition,
} from "@/lib/navigation/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
import {
  KeptPage,
  PendingRoute,
  useNavigation,
  usePathname,
  useSearchParams,
  useUrlPathname,
  useUrlQuery,
} from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import {
  namesSharedChat,
  sharedChatLink,
  useOpenedSharedChats,
} from "@/lib/chat/sharedChat";
import { AppChromeLoader } from "@/layouts/chromes/AppChromeLoader";
import { useRefreshPlaygroundTrial } from "@/lib/playground-trial/hooks";
import ChromeHeaderEnd, {
  useHasChromeHeaderEnd,
} from "@/layouts/chromes/ChromeHeaderEnd";
import { useQueryController } from "@/providers/QueryControllerProvider";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useIncognito } from "@/providers/IncognitoProvider";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import { PANEL_TOGGLE_ROOM } from "@/lib/outputPanel/layout";
import PlaygroundReadOnlyRegion from "@/sections/playground-trial/PlaygroundReadOnlyRegion";
import ReadOnlyExplainer from "@/sections/playground-trial/ReadOnlyExplainer";
import TitleCrumbs, { type TitleCrumb } from "@/layouts/chromes/TitleCrumbs";

interface ChatTitleProps {
  sessionId: string;
  title: string;
}

/**
 * The chat's title, after its project when it is in one, and before the open
 * subagent: `project / chat / subagent`, as T3 Code. Each crumb but the last
 * links to its page.
 */
function ChatTitle({ sessionId, title }: ChatTitleProps) {
  const appPosition = useAppPosition();
  const project = useActiveProject();
  const { shownId, hrefFor } = useSubagentNavigation();
  const { agents } = useChatSubagents(sessionId);
  const agent = shownId
    ? agents.find((candidate) => candidate.id === shownId)
    : undefined;

  const crumbs: TitleCrumb[] = [
    ...(project
      ? [
          {
            key: "project",
            label: project.name,
            link: appPosition.linkToProject(project.id),
            truncate: true,
          },
        ]
      : []),
    {
      key: "chat",
      label: title,
      link: agent ? { href: hrefFor(null) } : undefined,
      truncate: true,
    },
    ...(agent
      ? [{ key: "subagent", label: subagentName(agent.path), truncate: false }]
      : []),
  ];

  return <TitleCrumbs crumbs={crumbs} />;
}

interface HeaderProps {
  /** Receives the title's place, which a shared chat fills. */
  titleSlotRef: (element: HTMLElement | null) => void;
}

function Header({ titleSlotRef }: HeaderProps) {
  const t = useTranslations("chat.appChrome");
  const appPosition = useAppPosition();
  const businessTier = useTierAtLeast(Tier.BUSINESS);
  const { state, setAppMode } = useQueryController();
  const isSearchModeAvailable = useIsSearchModeAvailable();
  const settings = useSettings();
  useRefreshPlaygroundTrial();
  const hasHeaderEnd = useHasChromeHeaderEnd();
  const { isMobile } = useScreenSize();
  const { setFolded } = useSidebarState();
  const storeSessionId = useChatSessionStore((state) => state.currentSessionId);
  const {
    incognitoAvailable,
    incognitoEnabled,
    incognitoLocked,
    incognitoSessionId,
    toggleIncognito,
    setIncognitoEnabled,
  } = useIncognito();
  const shareModal = useCreateModal();
  const [modePopoverOpen, setModePopoverOpen] = useState(false);
  const { setCurrentMessageFiles } = useProjectsContext();
  const { currentChatSession, currentChatSessionId, removeSession } =
    useChatSessions();
  const { exportItems } = useChatExportMenu(currentChatSession);
  const navigation = useNavigation();

  const showIncognitoStart =
    appPosition.isNewSession() &&
    incognitoAvailable &&
    !incognitoEnabled &&
    !incognitoLocked;

  const customHeaderContent = settings.enterprise?.custom_header_content;
  const showHeaderContent =
    !!customHeaderContent &&
    (appPosition.isChat() ||
      appPosition.isNewSession() ||
      appPosition.isAgent());

  const effectiveMode: AppMode =
    appPosition.isNewSession() && state.phase === "idle"
      ? state.appMode
      : "chat";

  // Incognito stays on until teardown returns, so the composer cannot submit
  // into a session being torn down. The server deletes that session's uploads
  // itself, including any that landed late.
  const handleExitIncognito = useCallback(async () => {
    const sessionId = currentChatSessionId ?? incognitoSessionId;
    const navigationAtExit = getNewSessionNavigation();
    if (sessionId) {
      let tornDown = false;
      try {
        tornDown = await endIncognitoSession(sessionId);
      } catch (error) {
        console.error("Failed to end incognito session:", error);
      }
      // Stay put on failure. Dropping the id is what would strand the context
      // and uploads, and the user can retry from here.
      if (!tornDown) {
        showErrorNotification("Could not end the incognito chat. Try again.");
        return;
      }
      if (currentChatSessionId) removeSession(currentChatSessionId);
    }
    if (navigationAtExit !== getNewSessionNavigation()) return;
    const liveChatId = useChatSessionStore.getState().currentSessionId;
    if (!currentChatSessionId && liveChatId === sessionId && liveChatId) {
      removeSession(liveChatId);
      useChatSessionStore.getState().setCurrentSession(null);
    }
    setIncognitoEnabled(false);
    setCurrentMessageFiles([]);
    if (currentChatSessionId || (liveChatId && liveChatId === sessionId)) {
      navigation.go("/app", { replace: true });
    }
  }, [
    currentChatSessionId,
    incognitoSessionId,
    setIncognitoEnabled,
    setCurrentMessageFiles,
    removeSession,
    navigation,
  ]);

  const sharedChatId = appPosition.sharedChat();
  const sharedChatTitle = useOpenedSharedChats(
    (state) => state.chats.find((chat) => chat.id === sharedChatId)?.title
  );
  const { exportItems: sharedExportItems } = useChatExportMenu(
    sharedChatId === null
      ? null
      : { id: sharedChatId, name: sharedChatTitle ?? "" },
    true
  );

  return (
    <>
      <shareModal.Provider>
        {currentChatSession && (
          <ShareChatSessionModal
            chatSession={currentChatSession}
            onClose={() => shareModal.toggle(false)}
          />
        )}
      </shareModal.Provider>

      {(appPosition.isChat() ||
        appPosition.isNewSession() ||
        appPosition.isAgent() ||
        appPosition.isProject() ||
        isMobile ||
        appPosition.isSharedChat() ||
        hasHeaderEnd) && (
        <RootLayout.Header>
          <div
            className="w-full h-full flex flex-row flex-wrap justify-center items-start p-2 sm:px-4"
            style={
              appPosition.isChattable()
                ? { paddingInlineEnd: `max(1rem, ${PANEL_TOGGLE_ROOM})` }
                : undefined
            }
          >
            <div className="flex-1 min-w-0 self-stretch flex flex-row items-center gap-2">
              {isMobile && (
                <Button
                  prominence="internal"
                  icon={SvgSidebar}
                  aria-label={t("openSidebar.ariaLabel")}
                  onClick={() => setFolded(false)}
                />
              )}
              {incognitoEnabled &&
                (appPosition.isChat() || appPosition.isNewSession()) && (
                  <SelectButton
                    chevron
                    disabled
                    icon={SvgEyeOff}
                    aria-label={t("incognitoPill.ariaLabel")}
                    data-testid="incognito-chat-pill"
                  >
                    {t("incognitoPill.label")}
                  </SelectButton>
                )}
              {businessTier &&
                isSearchModeAvailable &&
                !incognitoEnabled &&
                appPosition.isNewSession() &&
                state.phase === "idle" && (
                  <Dropdown
                    open={modePopoverOpen}
                    onOpenChange={setModePopoverOpen}
                  >
                    <Dropdown.Trigger asChild>
                      <SelectButton
                        chevron
                        aria-label={t("modeButton.ariaLabel")}
                        icon={
                          effectiveMode === "search"
                            ? SvgSearchMenu
                            : SvgBubbleText
                        }
                        interaction={modePopoverOpen ? "hover" : "rest"}
                      >
                        {effectiveMode === "search"
                          ? t("mode.search.label")
                          : t("mode.chat.label")}
                      </SelectButton>
                    </Dropdown.Trigger>
                    <Dropdown.Data
                      label={t("modeButton.ariaLabel")}
                      value={effectiveMode}
                      onSelect={(option) =>
                        setAppMode(
                          option.value === "search" ? "search" : "chat"
                        )
                      }
                      items={[
                        {
                          kind: "option",
                          value: "search",
                          icon: SvgSearchMenu,
                          title: t("mode.search.label"),
                          description: t("mode.search.description"),
                        },
                        {
                          kind: "option",
                          value: "chat",
                          icon: SvgBubbleText,
                          title: t("mode.chat.label"),
                          description: t("mode.chat.description"),
                        },
                      ]}
                    />
                  </Dropdown>
                )}
              {appPosition.isChat() &&
                currentChatSession?.id === appPosition.chat() &&
                currentChatSession.name && (
                  <div className="min-w-0 px-2">
                    <ChatTitle
                      sessionId={currentChatSession.id}
                      title={currentChatSession.name}
                    />
                  </div>
                )}
              {appPosition.isSharedChat() && (
                <div ref={titleSlotRef} className="flex-1 min-w-0 px-2" />
              )}
            </div>

            {showHeaderContent && (
              <div className="flex flex-col items-center overflow-hidden order-last basis-full py-2 sm:py-0 sm:order-0 sm:basis-auto sm:flex-1">
                <span className="text-center w-full">
                  <Text color="text-03">{customHeaderContent}</Text>
                </span>
              </div>
            )}

            {/* Without center content, the left side takes the free room */}
            <div
              className={cn(
                "flex justify-end items-center",
                showHeaderContent ? "flex-1" : "shrink-0"
              )}
            >
              {hasHeaderEnd && (
                <FrostedDiv className="flex shrink flex-row items-center">
                  <ChromeHeaderEnd />
                </FrostedDiv>
              )}
              {(showIncognitoStart ||
                (incognitoEnabled &&
                  (appPosition.isChat() || appPosition.isNewSession()))) && (
                <FrostedDiv className="flex shrink flex-row items-center">
                  {showIncognitoStart && (
                    <Button
                      icon={SvgEyeOff}
                      prominence="tertiary"
                      onClick={toggleIncognito}
                      aria-label={t("incognitoStart.ariaLabel")}
                      tooltip={t("incognitoStart.tooltip")}
                    />
                  )}
                  {incognitoEnabled && (
                    <Button
                      icon={SvgX}
                      prominence="tertiary"
                      onClick={() => void handleExitIncognito()}
                      aria-label={t("incognitoExit.ariaLabel")}
                      tooltip={t("incognitoExit.tooltip")}
                    />
                  )}
                </FrostedDiv>
              )}
              {sharedChatId !== null &&
                sharedChatTitle !== undefined && (
                  // The owner's menu, for a reader: they pass the link on, as
                  // only the owner changes who can open the chat. Only for a
                  // chat that loaded: its title names the export, and a chat
                  // that is not found has no link.
                  <FrostedDiv className="flex shrink flex-row items-center">
                    <Dropdown width={60} align="end">
                      <Dropdown.Trigger asChild>
                        <Button
                          icon={SvgShare}
                          prominence="tertiary"
                          aria-label={t("shareMenu.label")}
                          tooltip={t("shareMenu.label")}
                          data-testid="share-chat-button"
                        />
                      </Dropdown.Trigger>
                      <Dropdown.Data
                        label={t("shareMenu.label")}
                        items={[
                          {
                            kind: "action",
                            id: "copy-link",
                            icon: SvgLink,
                            title: t("sharedChat.copyLink.label"),
                            onSelect: () =>
                              void copyText(sharedChatLink(sharedChatId)).catch(
                                () =>
                                  toast.error(
                                    t("sharedChat.copyLink.failed.message")
                                  )
                              ),
                          },
                          ...sharedExportItems,
                        ]}
                      />
                    </Dropdown>
                  </FrostedDiv>
                )}
              {appPosition.isChat() &&
                currentChatSession &&
                currentChatSession.id === appPosition.chat() &&
                !incognitoEnabled && (
                  <FrostedDiv className="flex shrink flex-row items-center">
                    <Dropdown width={60} align="end">
                      <Dropdown.Trigger asChild>
                        <Button
                          icon={SvgShare}
                          prominence="tertiary"
                          interaction={shareModal.isOpen ? "hover" : undefined}
                          aria-label={t("shareMenu.label")}
                          tooltip={t("shareMenu.label")}
                          data-testid="share-chat-button"
                        />
                      </Dropdown.Trigger>
                      <Dropdown.Data
                        label={t("shareMenu.label")}
                        items={[
                          {
                            kind: "action",
                            id: "share",
                            icon: SvgShare,
                            title: t("share.label"),
                            onSelect: () => shareModal.toggle(true),
                          },
                          ...exportItems,
                        ]}
                      />
                    </Dropdown>
                  </FrostedDiv>
                )}
              {sharedChatId !== null &&
                sharedChatTitle !== undefined && (
                  // A reader sees the shared chat's agents, and opens each
                  <FrostedDiv className="flex shrink flex-row items-center">
                    <ChatActivity
                      key={sharedChatId}
                      sessionId={sharedChatId}
                      shared
                    />
                  </FrostedDiv>
                )}
              {appPosition.isChat() &&
                storeSessionId !== null &&
                storeSessionId === appPosition.chat() &&
                !incognitoEnabled && (
                  <FrostedDiv className="flex shrink flex-row items-center">
                    <ChatActivity
                      key={storeSessionId}
                      sessionId={storeSessionId}
                    />
                  </FrostedDiv>
                )}
            </div>
          </div>
        </RootLayout.Header>
      )}
    </>
  );
}

function Footer() {
  const appPosition = useAppPosition();
  const customFooterContent = useCustomFooterContent();

  return (
    <RootLayout.Footer>
      <div
        className={cn(
          // Wrapping a long disclaimer needs both halves. `[&>*]:min-w-0`
          // lets the text shrink, since a flex item's min-width is `auto`
          // and otherwise holds it at its min-content width. `wordWrap` on
          // the Text below then lets an unbroken run split, which ordinary
          // wrapping will not do — it only breaks at whitespace, so a
          // pasted URL or one long token would still overflow.
          "relative w-full flex flex-row justify-center items-center gap-2 px-2 sm:px-4 mt-auto [&>*]:min-w-0",
          // # Note (from @raunakab):
          //
          // The conditional rendering of vertical padding based on the current page is intentional.
          // The `AppInputBar` has `shadow-box-01` applied, which extends ~14px below it.
          // Because the content area in `AppChrome` uses `overflow-auto`, the shadow would be
          // clipped at the container boundary — causing a visible rendering artefact.
          //
          // To fix this, `AppPage.tsx` uses animated spacer divs around `AppInputBar` to
          // give the shadow breathing room. However, that extra space adds visible gap
          // between the input and the Footer. To compensate, we remove the Footer's top
          // padding on a chat page, the user's own or a shared one: both
          // render `ChatShell`. The bottom padding equals that 14px spacer, so
          // the text sits midway between the input and the window's edge.
          //
          // There is a corresponding note inside `AppInputBar.tsx` and `AppPage.tsx`
          // explaining this. Please refer to those notes as well.
          appPosition.isChattable() ? "pb-3.5" : "py-2"
        )}
      >
        <Text
          font="secondary-action"
          color="text-03"
          as="p"
          wordWrap="wrap-anywhere"
          textPosition="text-center"
        >
          {markdown(customFooterContent)}
        </Text>
      </div>
    </RootLayout.Footer>
  );
}

export interface AppChromeProps {
  children: React.ReactNode;
}

const CHAT_PATH = "/app";

/** /app shows a chat: the user's own, or with `sharedChatId` a shared one. */
function useOnChatPath(): boolean {
  return useUrlPathname() === CHAT_PATH;
}

/**
 * The chat page lives here, not in /app's page: it stays mounted, hidden,
 * while another window or a shared chat shows, so going back to the chat
 * shows it at once instead of building it again.
 */
function useOnOwnChat(): boolean {
  const onChatPath = useOnChatPath();
  const query = useUrlQuery();
  return onChatPath && !namesSharedChat(query);
}

/**
 * A shared chat, which the URL's query names; see `SharedAppPageLoader`.
 * Memoized: the page registers its right panel with the chrome, and a chrome
 * render that rendered the page again would register it again, without end.
 */
const SharedChatPage = memo(function SharedChatPage() {
  const onChatPath = useOnChatPath();
  const query = useUrlQuery();
  if (!onChatPath || !namesSharedChat(query)) return null;
  return <SharedAppPageLoader />;
});

/** The other pages of /app. Hidden at once when the URL names the chat. */
function RoutedPages({ children }: { children: ReactNode }) {
  const onChat = useOnChatPath();
  return <div className={onChat ? "hidden" : "contents"}>{children}</div>;
}

function KeptAppPage() {
  const onChat = useOnOwnChat();
  const searchParams = useSearchParams();
  const firstMessage = searchParams.get("firstMessage") ?? undefined;
  // The first mount waits for Next's URL: the page reads its chat from it.
  const rendered =
    usePathname() === CHAT_PATH &&
    !searchParams.get(SEARCH_PARAM_NAMES.SHARED_CHAT_ID);
  const [visited, setVisited] = useState(rendered);
  if (rendered && !visited) setVisited(true);
  if (!visited) return null;
  return (
    <KeptPage shown={onChat}>
      <AppPage firstMessage={firstMessage} />
    </KeptPage>
  );
}

export default function AppChrome({ children }: AppChromeProps) {
  const [rightPanel, setRightPanel] = useState<ReactNode>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const [panelToggleSlot, setPanelToggleSlot] = useState<HTMLElement | null>(
    null
  );
  const [activitySlot, setActivitySlot] = useState<HTMLElement | null>(null);
  const [headerTitleSlot, setHeaderTitleSlot] = useState<HTMLElement | null>(
    null
  );
  const workspaceElements = useMemo(
    () => ({
      workspace: workspaceRef,
      page: pageRef,
      panelToggleSlot,
      activitySlot,
      headerTitleSlot,
    }),
    [panelToggleSlot, activitySlot, headerTitleSlot]
  );

  const appPosition = useAppPosition();
  useAppDocumentTitle();

  const { hasBackground, appBackgroundUrl } = useAppBackground();
  const { resolvedTheme } = useTheme();
  const { isSafari } = useBrowserInfo();
  const isLightMode = resolvedTheme === "light";
  const showBackground =
    hasBackground && (appPosition.isChat() || appPosition.isNewSession());

  const horizontalBlurMask = `linear-gradient(
    to right,
    transparent 0%,
    black max(0%, calc(50% - 25rem)),
    black min(100%, calc(50% + 25rem)),
    transparent 100%
  )`;

  const inputWasFocused = useRef(false);

  // Track whether the chat input was focused before a mousedown, so we can
  // restore focus on mouseup if no text was selected. This preserves
  // click-drag text selection while keeping the input focused on plain clicks.
  const handleMouseDown = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      const activeEl = document.activeElement;
      const isFocused =
        activeEl instanceof HTMLElement &&
        activeEl.id === "onyx-chat-input-textbox";
      const target = event.target;
      const isInteractive =
        target instanceof HTMLElement && !!target.closest(INTERACTIVE_SELECTOR);
      inputWasFocused.current = isFocused && !isInteractive;
    },
    []
  );

  const handleMouseUp = useCallback(() => {
    if (!inputWasFocused.current) return;
    inputWasFocused.current = false;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) return;
    const textarea = document.getElementById("onyx-chat-input-textbox");
    if (textarea && document.activeElement !== textarea) {
      textarea.focus();
    }
  }, []);

  return (
    <RootLayoutRightPanelSlotContext.Provider value={setRightPanel}>
      <RootLayout.App
        data-main-container
        onMouseDown={handleMouseDown}
        onMouseUp={handleMouseUp}
      >
        <div
          ref={workspaceRef}
          className="@container/workspace relative flex flex-row flex-1 min-h-0"
        >
          <AppWorkspaceElementsContext.Provider value={workspaceElements}>
            <div ref={setPanelToggleSlot} />
            <div
              ref={pageRef}
              data-app-page
              className={cn(
                "@container relative isolate flex-1 flex flex-col min-h-0",
                // A docked activity card covers the workspace's end below the
                // header: the chat's scrolled content and its input row (both
                // `data-activity-room`) and the footer make room. Each target
                // is named: with `*` as the target, each change to the page
                // computes the style of all its elements again. The header
                // and the scroller keep their width, so the buttons and the
                // scrollbar stay at the end. Each keeps its 1rem end gutter
                // (`CHAT_GUTTER`) as the least, so docking never moves the
                // column on a wide screen; it adds only what the card
                // (21.5rem) needs beyond the centered column's room
                // (`--app-chat-column-width`, reading or wide): 2 * 21.5rem +
                // 1rem start gutter + column - 100%, and never more than the
                // card itself.
                "@min-[60rem]/workspace:has-[[data-activity-docked]]:[&_[data-activity-room]]:pe-[clamp(1rem,calc(44rem_+_var(--app-chat-column-width,45rem)_-_100%),21.5rem)]",
                "@min-[60rem]/workspace:has-[[data-activity-docked]]:[&>footer]:pe-[clamp(1rem,calc(44rem_+_var(--app-chat-column-width,45rem)_-_100%),21.5rem)]",
                showBackground && "bg-cover bg-center bg-fixed"
              )}
              style={
                showBackground
                  ? { backgroundImage: `url(${appBackgroundUrl})` }
                  : undefined
              }
            >
              {showBackground && !isLightMode && (
                <div
                  className="absolute z-[-1] inset-0 pointer-events-none"
                  style={{
                    background: `
                  linear-gradient(to bottom, rgba(0, 0, 0, 0.4) 0%, transparent 4rem),
                  linear-gradient(to top, rgba(0, 0, 0, 0.4) 0%, transparent 4rem)
                `,
                  }}
                />
              )}
              {showBackground && appPosition.isChat() && (
                <>
                  <div className="absolute z-[-1] inset-0 backdrop-blur-[1px] pointer-events-none" />
                  {isSafari ? (
                    <div
                      className="absolute z-[-1] inset-0 bg-cover bg-center bg-fixed pointer-events-none"
                      style={{
                        backgroundImage: `url(${appBackgroundUrl})`,
                        filter: "blur(16px)",
                        maskImage: horizontalBlurMask,
                        WebkitMaskImage: horizontalBlurMask,
                      }}
                    />
                  ) : (
                    <div
                      className="absolute z-[-1] inset-0 backdrop-blur-md transition-all duration-600 pointer-events-none"
                      style={{
                        maskImage: horizontalBlurMask,
                        WebkitMaskImage: horizontalBlurMask,
                      }}
                    />
                  )}
                </>
              )}

              <Header titleSlotRef={setHeaderTitleSlot} />
              <RootLayout.MainContent>
                <KeptAppPage />
                <SharedChatPage />
                <RoutedPages>
                  <PendingRoute base="/app" loader={<AppChromeLoader />}>
                    {/* Reading a chat is the point of the read-only week; the
                        composer locks itself there. */}
                    <PlaygroundReadOnlyRegion
                      exempt={appPosition.isChatSurface()}
                    >
                      {children}
                    </PlaygroundReadOnlyRegion>
                  </PendingRoute>
                </RoutedPages>
              </RootLayout.MainContent>
              <Footer />
              <div ref={setActivitySlot} />
            </div>
            {rightPanel}
          </AppWorkspaceElementsContext.Provider>
        </div>
        <ReadOnlyExplainer />
      </RootLayout.App>
    </RootLayoutRightPanelSlotContext.Provider>
  );
}
