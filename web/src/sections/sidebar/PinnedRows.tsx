"use client";

import { useTranslations } from "next-intl";
import type { PinnedHostedPage } from "@onyx-ai/shared/api";
import { Button, Hoverable, SidebarTab } from "@opal/components";
import { SvgX } from "@opal/icons";
import { toast } from "@opal/layouts";
import { CurrentUrl, useNavigation, usePathname } from "@opal/navigation";
import type { ChatSession } from "@/app/app/types";
import useChatSessions from "@/hooks/useChatSessions";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import {
  usePinnedHostedPages,
  useSetHostedPagePinned,
} from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useProjects } from "@/lib/projects/hooks";
import { getFileIcon, noProp } from "@/lib/utils";
import ChatButton from "@/sections/sidebar/ChatButton";
import PinnedMarker from "@/sections/sidebar/PinnedMarker";

type Pin = { time: number } & (
  | { kind: "chat"; chatSession: ChatSession }
  | { kind: "page"; page: PinnedHostedPage }
);

function pinTime(pinnedAt: string | null | undefined): number {
  return pinnedAt ? Date.parse(pinnedAt) : 0;
}

/** The chats and hosted pages that the user pinned, newest pin first. */
export function usePins(): Pin[] {
  const { data: pages } = usePinnedHostedPages();
  const { pinnedChatSessions } = useChatSessions();
  return [
    ...(pages ?? []).map(
      (page): Pin => ({ kind: "page", time: pinTime(page.pinned_at), page })
    ),
    ...pinnedChatSessions.map(
      (chatSession): Pin => ({
        kind: "chat",
        time: pinTime(chatSession.pinned_at),
        chatSession,
      })
    ),
  ].sort((a, b) => b.time - a.time);
}

function PinnedPageRow({ page }: { page: PinnedHostedPage }) {
  const t = useTranslations("sidebar.chatButton");
  const navigation = useNavigation();
  const pathname = usePathname();
  const setPinned = useSetHostedPagePinned();
  const href = hostedPagePath(page.artifact_id);
  return (
    <Hoverable.Root group="PinnedPageRow">
      <SidebarTab
        icon={getFileIcon(page.name)}
        {...navigation.linkTo(href)}
        selected={pathname === href}
        rightChildrenAtRest="1.25rem"
        rightChildren={
          <Hoverable.Item
            group="PinnedPageRow"
            variant="replace-on-hover"
            resting={<PinnedMarker />}
          >
            <Button
              icon={SvgX}
              prominence="internal"
              size="sm"
              aria-label={t("unpin.label")}
              tooltip={t("unpin.label")}
              onClick={noProp(() => {
                setPinned(page, false).catch(() =>
                  toast.error(t("unpinError.message"))
                );
              })}
            />
          </Hoverable.Item>
        }
      >
        {publishedFileLabel(page)}
      </SidebarTab>
    </Hoverable.Root>
  );
}

/** The rows of `pins` for the top of Recents: a chat as its row, a page as a
 * link to it. A pinned chat of a project also stays in its project. */
export default function PinnedRows({ pins }: { pins: Pin[] }) {
  const appPosition = useAppPosition();
  const currentChatId = appPosition.isChat() ? appPosition.chat() : null;
  const { projects } = useProjects();
  return pins.map((pin) =>
    pin.kind === "page" ? (
      <PinnedPageRow key={pin.page.artifact_id} page={pin.page} />
    ) : (
      <CurrentUrl
        key={pin.chatSession.id}
        current={pin.chatSession.id === currentChatId}
      >
        <ChatButton
          chatSession={pin.chatSession}
          project={projects.find((project) =>
            project.chat_sessions.some((chat) => chat.id === pin.chatSession.id)
          )}
          nested={false}
          pinMarker
        />
      </CurrentUrl>
    )
  );
}
