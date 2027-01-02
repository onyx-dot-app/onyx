"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from "react";
import { useLocale, useTranslations } from "next-intl";
import type { Route } from "next";
import { useQueryController } from "@/providers/QueryControllerProvider";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useNavigation } from "@opal/navigation";
import { useHotkey } from "@opal/hooks";
import { Section, useSidebarState } from "@opal/layouts";
import useBrowserInfo from "@/hooks/useBrowserInfo";
import { toggleRightPanelInChat } from "@/app/app/stores/useChatSessionStore";
import { CHAT_SHORTCUTS } from "@/lib/shortcuts/constants";
import { useChatShortcutActions } from "@/lib/shortcuts/hooks";
import { formatHotkey, isModalOpen } from "@/lib/shortcuts/utils";
import CommandMenu, {
  useCommandMenuContext,
} from "@/refresh-components/commandmenu/CommandMenu";
import { Text } from "@opal/components";
import { timeAgo } from "@opal/time";
import { highlightMatch } from "@/lib/sidebar/utils";
import useChatSearchOptimistic, {
  useChatPanelShown,
} from "@/lib/sidebar/hooks";
import { useHostedPageSearch } from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import {
  SvgEditBig,
  SvgBubbleText,
  SvgBrowserFile,
  SvgArrowUpDown,
  SvgKeystroke,
  SvgSidebar,
  SvgCpu,
  SvgChevronUp,
  SvgChevronDown,
  SvgSearch,
} from "@opal/icons";
import { openChatFind, useChatFindStore } from "@/lib/chatFind/store";
import type { IconFunctionComponent } from "@opal/types";

/**
 * Dynamic footer that shows contextual action labels based on highlighted item type
 */
function DynamicFooter() {
  const t = useTranslations("sidebar");
  const { highlightedItemType } = useCommandMenuContext();

  const actionLabel =
    highlightedItemType === "filter"
      ? t("chatSearch.footer.showAllAction.label")
      : t("chatSearch.footer.openAction.label");

  return (
    <CommandMenu.Footer
      leftActions={
        <>
          <CommandMenu.FooterAction
            icon={SvgArrowUpDown}
            label={t("chatSearch.footer.selectAction.label")}
          />
          <CommandMenu.FooterAction icon={SvgKeystroke} label={actionLabel} />
        </>
      }
    />
  );
}

function LoadingRow() {
  return (
    <Section
      flexDirection="row"
      justifyContent="center"
      alignItems="center"
      height="fit"
      padding={3}
    >
      <div className="h-5 w-5 animate-spin rounded-full border-2 border-solid border-text-04 border-t-text-02" />
    </Section>
  );
}

interface ChatSearchControls {
  open: () => void;
  isOpen: boolean;
}

const ChatSearchContext = createContext<ChatSearchControls | null>(null);

interface ChatSearchTriggerProps {
  /** Renders the control that opens the menu. `isOpen` lets it show a selected state. */
  children: (open: () => void, isOpen: boolean) => React.ReactNode;
}

/** A control for the `ChatSearchCommandMenu` around it. */
export function ChatSearchTrigger({ children }: ChatSearchTriggerProps) {
  const controls = useContext(ChatSearchContext);
  if (!controls)
    throw new Error("ChatSearchTrigger must be inside ChatSearchCommandMenu");
  return <>{children(controls.open, controls.isOpen)}</>;
}

interface ChatSearchCommandMenuProps {
  /** The tree whose `ChatSearchTrigger`s open this menu. */
  children: React.ReactNode;
}

interface ShortcutAction {
  value: string;
  icon: IconFunctionComponent;
  label: string;
  hotkey: string;
  run: () => void;
}

export default function ChatSearchCommandMenu({
  children,
}: ChatSearchCommandMenuProps) {
  const t = useTranslations("sidebar");
  const locale = useLocale();
  const [open, setOpen] = useState(false);
  const [searchValue, setSearchValue] = useState("");
  const [activeFilter, setActiveFilter] = useState<
    "all" | "chats" | "artifacts"
  >("all");
  const appPosition = useAppPosition();
  const navigation = useNavigation();
  const { state } = useQueryController();
  const showingSearch =
    state.phase === "searching" ||
    state.phase === "search-results" ||
    (appPosition.isNewSession() &&
      state.phase === "idle" &&
      state.appMode === "search");

  // Constants for preview limits
  const PREVIEW_CHATS_LIMIT = 4;
  const PREVIEW_ARTIFACTS_LIMIT = 4;

  const shouldUseOptimisticSearch =
    activeFilter !== "artifacts" &&
    (searchValue.trim().length > 0 || activeFilter === "chats");

  const {
    results: filteredChats,
    isSearching,
    hasMore,
    isLoadingMore,
    sentinelRef,
  } = useChatSearchOptimistic({
    searchQuery: searchValue,
    enabled: shouldUseOptimisticSearch,
  });

  const displayedChats = useMemo(() => {
    if (activeFilter === "all" && !searchValue.trim()) {
      return filteredChats.slice(0, PREVIEW_CHATS_LIMIT);
    }
    return filteredChats;
  }, [filteredChats, activeFilter, searchValue]);

  const {
    results: artifacts,
    isLoading: isLoadingArtifacts,
    hasMore: hasMoreArtifacts,
    sentinelRef: artifactSentinelRef,
  } = useHostedPageSearch(searchValue, open && activeFilter !== "chats");

  const displayedArtifacts = useMemo(() => {
    if (activeFilter === "all" && !searchValue.trim()) {
      return artifacts.slice(0, PREVIEW_ARTIFACTS_LIMIT);
    }
    return artifacts;
  }, [artifacts, activeFilter, searchValue]);

  const headerFilters = useMemo(() => {
    if (activeFilter === "chats") {
      return [{ id: "chats", label: t("chatSearch.sessionsFilter.label") }];
    }
    if (activeFilter === "artifacts") {
      return [
        { id: "artifacts", label: t("chatSearch.artifactsFilter.label") },
      ];
    }
    return [];
  }, [activeFilter, t]);

  const handleFilterRemove = useCallback(() => {
    setActiveFilter("all");
  }, []);

  const restoreFocusRef = useRef<HTMLElement | null>(null);
  const handleOpenChange = useCallback((newOpen: boolean) => {
    if (newOpen) {
      const focused = document.activeElement;
      restoreFocusRef.current = focused instanceof HTMLElement ? focused : null;
    } else {
      setSearchValue("");
      setActiveFilter("all");
    }
    setOpen(newOpen);
  }, []);

  const handleOpen = useCallback(
    () => handleOpenChange(true),
    [handleOpenChange]
  );
  const handleChatSelect = useCallback(
    (chatId: string) => {
      appPosition.openChat(chatId);
      handleOpenChange(false);
    },
    [appPosition, handleOpenChange]
  );

  const handleArtifactSelect = useCallback(
    (artifactId: string) => {
      navigation.go(hostedPagePath(artifactId));
      handleOpenChange(false);
    },
    [navigation, handleOpenChange]
  );

  const handleEmptyBackspace = useCallback(() => {
    if (activeFilter !== "all") {
      setActiveFilter("all");
    } else {
      handleOpenChange(false);
    }
  }, [activeFilter, handleOpenChange]);

  const hasSearchValue = searchValue.trim().length > 0;

  useHotkey(CHAT_SHORTCUTS.commandPalette, () => handleOpenChange(!open), {
    whileTyping: true,
    shouldHandle: () => open || !isModalOpen(),
  });

  const { isMac } = useBrowserInfo();
  const { setFolded } = useSidebarState();
  const shortcutActions = useChatShortcutActions();
  const keyNames = {
    ctrl: t("chatSearch.keys.ctrl"),
    alt: t("chatSearch.keys.alt"),
    shift: t("chatSearch.keys.shift"),
  };
  const shortcutLabel = (hotkey: string) =>
    formatHotkey(hotkey, isMac, keyNames);

  // Actions run after the menu has returned focus, so a popover they open
  // does not close at once.
  const afterCloseRef = useRef<(() => void) | null>(null);
  const handleCloseAutoFocus = (event: Event) => {
    const target = restoreFocusRef.current;
    restoreFocusRef.current = null;
    if (target?.isConnected) {
      event.preventDefault();
      target.focus();
    }
    const action = afterCloseRef.current;
    afterCloseRef.current = null;
    action?.();
  };

  // Only a chat whose find bar has mounted can open it.
  const findAvailable = useChatFindStore((state) => state.mounted > 0);
  const chatShown = useChatPanelShown();
  const shortcutItems: ShortcutAction[] = [
    {
      value: "new-session",
      icon: SvgEditBig,
      label: t("chatSearch.newSession.label"),
      hotkey: CHAT_SHORTCUTS.newChat,
      run: shortcutActions.newChat,
    },
    {
      value: "toggle-sidebar",
      icon: SvgSidebar,
      label: t("chatSearch.shortcuts.toggleSidebar.label"),
      hotkey: CHAT_SHORTCUTS.toggleSidebar,
      run: () => setFolded((folded) => !folded),
    },
    // Only over a shown chat, as the shortcut.
    ...(chatShown
      ? [
          {
            value: "toggle-output-panel",
            icon: SvgSidebar,
            label: t("chatSearch.shortcuts.toggleOutputPanel.label"),
            hotkey: CHAT_SHORTCUTS.toggleOutputPanel,
            run: toggleRightPanelInChat,
          },
        ]
      : []),
    {
      value: "change-model",
      icon: SvgCpu,
      label: t("chatSearch.shortcuts.changeModel.label"),
      hotkey: CHAT_SHORTCUTS.openModelPicker,
      run: shortcutActions.toggleModelPicker,
    },
    {
      value: "previous-chat",
      icon: SvgChevronUp,
      label: t("chatSearch.shortcuts.previousChat.label"),
      hotkey: CHAT_SHORTCUTS.previousChat,
      run: shortcutActions.previousChat,
    },
    {
      value: "next-chat",
      icon: SvgChevronDown,
      label: t("chatSearch.shortcuts.nextChat.label"),
      hotkey: CHAT_SHORTCUTS.nextChat,
      run: shortcutActions.nextChat,
    },
    ...(findAvailable
      ? [
          {
            value: "find-in-chat",
            icon: SvgSearch,
            label: t("chatSearch.shortcuts.findInChat.label"),
            hotkey: CHAT_SHORTCUTS.find,
            run: openChatFind,
          },
        ]
      : []),
  ];
  const searchTerm = searchValue.trim().toLowerCase();
  const visibleShortcutItems =
    activeFilter === "all"
      ? shortcutItems.filter(
          (item) =>
            !(showingSearch && item.value === "change-model") &&
            item.label.toLowerCase().includes(searchTerm)
        )
      : [];

  const timestamp =
    (time: string) =>
    ({ isHighlighted }: { isHighlighted: boolean }) =>
      isHighlighted ? (
        <Text font="figure-keystroke" color="text-02">
          ↵
        </Text>
      ) : (
        <Text
          font="secondary-body"
          color="text-03"
          data-testid="command-menu-timestamp"
        >
          {timeAgo(time, locale) ?? ""}
        </Text>
      );

  const controls = useMemo(
    () => ({ open: handleOpen, isOpen: open }),
    [handleOpen, open]
  );

  return (
    <ChatSearchContext.Provider value={controls}>
      {children}

      <CommandMenu open={open} onOpenChange={handleOpenChange}>
        <CommandMenu.Content onCloseAutoFocus={handleCloseAutoFocus}>
          <CommandMenu.Header
            placeholder={t("chatSearch.searchInput.placeholder")}
            value={searchValue}
            onValueChange={setSearchValue}
            filters={headerFilters}
            onFilterRemove={handleFilterRemove}
            onClose={() => handleOpenChange(false)}
            onEmptyBackspace={handleEmptyBackspace}
          />

          <CommandMenu.List
            emptyMessage={
              hasSearchValue
                ? t("chatSearch.list.noResults.text")
                : t("chatSearch.list.empty.text")
            }
          >
            {activeFilter !== "artifacts" && displayedChats.length > 0 && (
              <>
                {searchValue.trim().length === 0 && (
                  <CommandMenu.Filter
                    value="recent-sessions"
                    onSelect={() => setActiveFilter("chats")}
                    isApplied={
                      activeFilter === "chats" ||
                      filteredChats.length <= PREVIEW_CHATS_LIMIT
                    }
                  >
                    {activeFilter === "chats"
                      ? t("chatSearch.recentFilter.label")
                      : t("chatSearch.recentSessionsFilter.label")}
                  </CommandMenu.Filter>
                )}
                {displayedChats.map((chat) => (
                  <CommandMenu.Item
                    key={chat.id}
                    value={`chat-${chat.id}`}
                    icon={SvgBubbleText}
                    rightContent={timestamp(chat.time)}
                    onSelect={() => handleChatSelect(chat.id)}
                  >
                    {highlightMatch(chat.label, searchValue)}
                  </CommandMenu.Item>
                ))}
                {activeFilter === "chats" && hasMore && (
                  <div ref={sentinelRef} className="h-1" aria-hidden="true" />
                )}
                {activeFilter === "chats" && (isLoadingMore || isSearching) && (
                  <LoadingRow />
                )}
              </>
            )}

            {activeFilter !== "chats" && displayedArtifacts.length > 0 && (
              <>
                {!hasSearchValue && (
                  <CommandMenu.Filter
                    value="recent-artifacts"
                    onSelect={() => setActiveFilter("artifacts")}
                    isApplied={
                      activeFilter === "artifacts" ||
                      artifacts.length <= PREVIEW_ARTIFACTS_LIMIT
                    }
                  >
                    {activeFilter === "artifacts"
                      ? t("chatSearch.recentFilter.label")
                      : t("chatSearch.recentArtifactsFilter.label")}
                  </CommandMenu.Filter>
                )}
                {hasSearchValue && activeFilter === "all" && (
                  <CommandMenu.Filter value="artifacts" isApplied>
                    {t("chatSearch.artifactsFilter.label")}
                  </CommandMenu.Filter>
                )}
                {displayedArtifacts.map((artifact) => (
                  <CommandMenu.Item
                    key={artifact.artifact_id}
                    value={`artifact-${artifact.artifact_id}`}
                    icon={SvgBrowserFile}
                    rightContent={timestamp(artifact.published_at)}
                    onSelect={() => handleArtifactSelect(artifact.artifact_id)}
                  >
                    {highlightMatch(artifact.title, searchValue)}
                  </CommandMenu.Item>
                ))}
                {activeFilter === "artifacts" && hasMoreArtifacts && (
                  <div
                    ref={artifactSentinelRef}
                    className="h-1"
                    aria-hidden="true"
                  />
                )}
                {activeFilter === "artifacts" && isLoadingArtifacts && (
                  <LoadingRow />
                )}
              </>
            )}

            {visibleShortcutItems.length > 0 && (
              <>
                <CommandMenu.Filter value="shortcuts" isApplied>
                  {t("chatSearch.shortcuts.title")}
                </CommandMenu.Filter>
                {visibleShortcutItems.map((item) => (
                  <CommandMenu.Action
                    key={item.value}
                    value={item.value}
                    icon={item.icon}
                    shortcut={shortcutLabel(item.hotkey)}
                    onSelect={() => {
                      afterCloseRef.current = item.run;
                    }}
                    defaultHighlight={hasSearchValue}
                  >
                    {item.label}
                  </CommandMenu.Action>
                ))}
              </>
            )}
          </CommandMenu.List>

          <DynamicFooter />
        </CommandMenu.Content>
      </CommandMenu>
    </ChatSearchContext.Provider>
  );
}
