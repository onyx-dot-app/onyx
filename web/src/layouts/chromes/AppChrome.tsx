"use client";

import { useTranslations } from "next-intl";
import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import {
  RootLayout,
  RootLayoutRightPanelSlotContext,
  Section,
} from "@opal/layouts";
import { cn, markdown } from "@opal/utils";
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
import { useSidebarState } from "@opal/layouts";
import useScreenSize from "@/hooks/useScreenSize";
import {
  SvgBubbleText,
  SvgEyeOff,
  SvgSearchMenu,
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
import { NavLink, PendingRoute, useNavigation } from "@opal/navigation";
import { AppChromeLoader } from "@/layouts/chromes/AppChromeLoader";
import { useQueryController } from "@/providers/QueryControllerProvider";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import { useIncognito } from "@/providers/IncognitoProvider";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import { PANEL_TOGGLE_ROOM } from "@/lib/outputPanel/layout";

interface ChatTitleProps {
  sessionId: string;
  title: string;
}

/** The chat's title; with a subagent open, `chat / subagent`, as T3 Code. */
function ChatTitle({ sessionId, title }: ChatTitleProps) {
  const { shownId, hrefFor } = useSubagentNavigation();
  const { agents } = useChatSubagents(sessionId);
  const agent = shownId
    ? agents.find((candidate) => candidate.id === shownId)
    : undefined;
  if (!agent)
    return (
      <Text
        as="p"
        font="main-ui-action"
        color="text-04"
        maxLines={1}
        overflowTooltip
      >
        {title}
      </Text>
    );
  return (
    <Section flexDirection="row" justifyContent="start" gap={0.5} height="fit">
      <Section alignItems="stretch" height="fit" grow={0}>
        <NavLink
          href={hrefFor(null)}
          shallow
          prefetch={false}
          className="min-w-0 hover:underline"
        >
          <Text
            as="p"
            font="main-ui-action"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {title}
          </Text>
        </NavLink>
      </Section>
      <Text font="main-ui-action" color="text-03">
        /
      </Text>
      <Section width="fit" height="fit">
        <Text
          as="p"
          font="main-ui-action"
          color="text-04"
          wordWrap="whitespace-nowrap"
        >
          {subagentName(agent.path)}
        </Text>
      </Section>
    </Section>
  );
}

function Header() {
  const t = useTranslations("chat.appChrome");
  const appPosition = useAppPosition();
  const businessTier = useTierAtLeast(Tier.BUSINESS);
  const { state, setAppMode } = useQueryController();
  const isSearchModeAvailable = useIsSearchModeAvailable();
  const settings = useSettings();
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
        isMobile) &&
        !appPosition.isSharedChat() && (
          <RootLayout.Header>
            <div
              className="w-full h-full flex flex-row flex-wrap justify-center items-start p-2 sm:px-4"
              style={
                appPosition.isChat()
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
              </div>

              {showHeaderContent && (
                <div className="flex flex-col items-center overflow-hidden order-last basis-full py-2 sm:py-0 sm:order-0 sm:basis-auto sm:flex-1">
                  <span className="text-center w-full">
                    <Text color="text-03">{customHeaderContent}</Text>
                  </span>
                </div>
              )}

              <div
                className={cn(
                  "flex justify-end items-center",
                  showHeaderContent ? "flex-1" : "shrink-0"
                )}
              >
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
                            interaction={
                              shareModal.isOpen ? "hover" : undefined
                            }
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
          "relative w-full flex flex-row justify-center items-center gap-2 px-2 sm:px-4 mt-auto [&>*]:min-w-0",
          appPosition.isChat() ? "pb-2" : "py-2"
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

export default function AppChrome({ children }: AppChromeProps) {
  const [rightPanel, setRightPanel] = useState<ReactNode>(null);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const pageRef = useRef<HTMLDivElement>(null);
  const [panelToggleSlot, setPanelToggleSlot] = useState<HTMLElement | null>(
    null
  );
  const [activitySlot, setActivitySlot] = useState<HTMLElement | null>(null);
  const workspaceElements = useMemo(
    () => ({
      workspace: workspaceRef,
      page: pageRef,
      panelToggleSlot,
      activitySlot,
    }),
    [panelToggleSlot, activitySlot]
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
                "@min-[60rem]/workspace:has-[[data-activity-docked]]:[&_[data-chat-scroll]>*]:pe-[clamp(1rem,calc(44rem_+_var(--app-chat-column-width,45rem)_-_100%),21.5rem)]",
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

              <Header />
              <RootLayout.MainContent>
                <PendingRoute base="/app" loader={<AppChromeLoader />}>
                  {children}
                </PendingRoute>
              </RootLayout.MainContent>
              <Footer />
              <div ref={setActivitySlot} />
            </div>
            {rightPanel}
          </AppWorkspaceElementsContext.Provider>
        </div>
      </RootLayout.App>
    </RootLayoutRightPanelSlotContext.Provider>
  );
}
