"use client";

import { useEffect, useRef, useState } from "react";
import useSWR, { useSWRConfig } from "swr";
import type { SharedChatStatus } from "@onyx-ai/shared/api";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  type DropdownMenuItem,
  SidebarTab,
  Text,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { useNowMinute } from "@opal/hooks";
import { SvgCheck, SvgLink, SvgMail, SvgMoreHorizontal } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useKeptPageShown } from "@opal/navigation";
import { timeAgo } from "@opal/time";
import { copyText } from "@opal/utils";
import { useChatExportMenu } from "@/lib/chat/hooks";
import {
  type OpenedSharedChat,
  sharedChatLink,
  useOpenedSharedChats,
} from "@/lib/chat/sharedChat";
import { errorHandlingFetcher, FetchError } from "@/lib/fetcher";
import { useAppPosition } from "@/lib/navigation/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { noProp } from "@/lib/utils";
import UnseenMarker from "@/refresh-components/UnseenMarker";

const STATUS_POLL_MS = 3000;

interface SharedChatButtonProps {
  chat: OpenedSharedChat;
}

/**
 * A shared chat's row in the sidebar. It reads as a chat's own row (`ChatButton`):
 * the time at rest, the options on hover or right-click, and a mark while
 * unread. A reader copies the chat's link, marks it and exports it; only its owner renames,
 * moves or deletes it.
 */
export default function SharedChatButton({ chat }: SharedChatButtonProps) {
  const t = useTranslations("sidebar");
  const tChrome = useTranslations("chat.appChrome");
  const locale = useLocale();
  // Re-renders each minute, so the row's time stays current.
  const nowMinute = useNowMinute();
  const appPosition = useAppPosition();
  const shown = useKeptPageShown();
  const setUnread = useOpenedSharedChats((state) => state.setUnread);
  const observe = useOpenedSharedChats((state) => state.observe);
  const forget = useOpenedSharedChats((state) => state.forget);
  const { mutate } = useSWRConfig();
  const open = appPosition.sharedChat() === chat.id;
  // The owner's side of the chat is not pushed to a reader: the row asks.
  const { data: status, error: statusError } = useSWR<SharedChatStatus>(
    SWR_KEYS.sharedChatStatus(chat.id),
    errorHandlingFetcher,
    { refreshInterval: STATUS_POLL_MS }
  );
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reports the polled status to the opened shared chats store
  useEffect(() => {
    if (status) observe(chat.id, status, open);
  }, [status, open, chat.id, observe]);
  // The owner made the chat private: the reader is out. The row goes, and
  // the chat's page reads again and finds nothing.
  const gone =
    statusError instanceof FetchError &&
    statusError.info?.error_code === "SESSION_NOT_FOUND";
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- drops the chat from the opened shared chats store and the SWR cache once the owner made it private
  useEffect(() => {
    if (!gone) return;
    forget(chat.id);
    // A row of this chat that mounts later, once it is shared again, reads
    // its status anew: this answer must not drop it too.
    void mutate(SWR_KEYS.sharedChatStatus(chat.id), undefined, {
      revalidate: false,
    });
    void mutate(SWR_KEYS.sharedChatSession(chat.id));
  }, [gone, chat.id, forget, mutate]);
  const { exportMenuItem } = useChatExportMenu(
    { id: chat.id, name: chat.title },
    true
  );
  const [menuOpen, setMenuOpen] = useState(false);
  // The menu's keys are handled on its trigger, so a menu opened from the
  // row needs focus there, as a chat's own row gives.
  const optionsRef = useRef<HTMLDivElement>(null);
  const focusOptionsOnOpen = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- focuses the options trigger after the context menu opens so its keyboard shortcuts work
  useEffect(() => {
    if (!menuOpen) {
      focusOptionsOnOpen.current = false;
      return;
    }
    if (!focusOptionsOnOpen.current) return;
    focusOptionsOnOpen.current = false;
    optionsRef.current?.querySelector("button")?.focus();
  }, [menuOpen]);
  const [contextPoint, setContextPoint] = useState<{
    x: number;
    y: number;
  } | null>(null);

  const menuItems: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "copy-link",
      icon: SvgLink,
      title: tChrome("sharedChat.copyLink.label"),
      onSelect: () => void copyText(sharedChatLink(chat.id)),
    },
    {
      kind: "action",
      id: "toggle-unread",
      icon: chat.unread ? SvgCheck : SvgMail,
      title: chat.unread
        ? t("chatButton.markRead.label")
        : t("chatButton.markUnread.label"),
      onSelect: () => setUnread(chat.id, !chat.unread),
    },
    exportMenuItem,
  ];

  const unreadMarker = chat.unread ? (
    <UnseenMarker
      label={t("chatButton.runStatus.done.label")}
      className="mx-2 block"
    />
  ) : null;
  const hasTime = !Number.isNaN(new Date(chat.timeUpdated).getTime());
  const timeLabel = hasTime ? (
    <Section width="fit" height="fit" className="me-1">
      <Text
        as="p"
        font="secondary-body"
        color="text-02"
        wordWrap="whitespace-nowrap"
      >
        {timeAgo(chat.timeUpdated, locale, true, nowMinute) ??
          t("chatButton.updatedNow.label")}
      </Text>
    </Section>
  ) : null;
  const restingMarker = unreadMarker ?? timeLabel;
  const optionsButton = (
    <Dropdown.Trigger asChild>
      <Button
        icon={SvgMoreHorizontal}
        prominence="internal"
        size="sm"
        interaction={menuOpen ? "hover" : "rest"}
        aria-label={t("chatButton.options.label")}
      />
    </Dropdown.Trigger>
  );

  return (
    <Dropdown
      width={60}
      side="right"
      open={menuOpen && shown}
      virtualAnchor={
        contextPoint
          ? {
              getBoundingClientRect: () =>
                new DOMRect(contextPoint.x, contextPoint.y, 0, 0),
            }
          : undefined
      }
      onOpenChange={(open) => {
        setMenuOpen(open);
        if (!open) setContextPoint(null);
      }}
    >
      <Hoverable.Root
        group="SharedChatButton"
        data-testid="SharedChatButton"
        onContextMenu={(event) => {
          event.preventDefault();
          setContextPoint({ x: event.clientX, y: event.clientY });
          setMenuOpen(true);
          focusOptionsOnOpen.current = true;
        }}
        interaction={menuOpen ? "hover" : "rest"}
      >
        <SidebarTab
          {...appPosition.linkToSharedChat(chat.id)}
          selected={open}
          loading={chat.running}
          rightChildren={
            <>
              <div
                role="presentation"
                ref={optionsRef}
                data-testid="SharedChatButton/options"
                onClick={noProp()}
              >
                {restingMarker ? (
                  <Hoverable.Item
                    group="SharedChatButton"
                    variant="replace-on-hover"
                    resting={restingMarker}
                  >
                    {optionsButton}
                  </Hoverable.Item>
                ) : (
                  <Hoverable.Item group="SharedChatButton">
                    {optionsButton}
                  </Hoverable.Item>
                )}
              </div>
              <Dropdown.Data
                label={t("chatButton.options.label")}
                items={menuItems}
              />
            </>
          }
          rightChildrenAtRest={unreadMarker ? true : timeLabel ? "2rem" : false}
        >
          {chat.title}
        </SidebarTab>
      </Hoverable.Root>
    </Dropdown>
  );
}
