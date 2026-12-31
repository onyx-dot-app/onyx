"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SvgBubbleText } from "@opal/icons";
import { SidebarLayouts } from "@opal/layouts";
import { CurrentUrl, useNavigation, usePathname } from "@opal/navigation";
import useChatSessions from "@/hooks/useChatSessions";
import { publishedFileLabel } from "@/lib/chat/publishedFiles";
import { usePinnedHostedPages } from "@/lib/hostedPages/hooks";
import { hostedPagePath } from "@/lib/hostedPages/svc";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useProjects } from "@/lib/projects/hooks";
import { getFileIcon } from "@/lib/utils";
import ChatButton from "@/sections/sidebar/ChatButton";

function pinTime(pinnedAt: string | null | undefined): number {
  return pinnedAt ? Date.parse(pinnedAt) : 0;
}

/** The chats and hosted pages that the user pinned, newest pin first: a chat
 * as its row in Recents, a page as a link to it. A pinned chat of a project
 * also stays in its project. It shows only when there is a pin. */
export default function PinnedSection() {
  const t = useTranslations("sidebar");
  const navigation = useNavigation();
  const pathname = usePathname();
  const appPosition = useAppPosition();
  const currentChatId = appPosition.isChat() ? appPosition.chat() : null;
  const { data: pages } = usePinnedHostedPages();
  const { pinnedChatSessions } = useChatSessions();
  const { projects } = useProjects();
  const pins = [
    ...(pages ?? []).map((page) => {
      const href = hostedPagePath(page.artifact_id);
      return {
        time: pinTime(page.pinned_at),
        row: (
          <SidebarTab
            key={page.artifact_id}
            icon={getFileIcon(page.name)}
            {...navigation.linkTo(href)}
            selected={pathname === href}
          >
            {publishedFileLabel(page)}
          </SidebarTab>
        ),
      };
    }),
    ...pinnedChatSessions.map((chatSession) => ({
      time: pinTime(chatSession.pinned_at),
      row: (
        <CurrentUrl
          key={chatSession.id}
          current={chatSession.id === currentChatId}
        >
          <ChatButton
            chatSession={chatSession}
            project={projects.find((project) =>
              project.chat_sessions.some((chat) => chat.id === chatSession.id)
            )}
            nested={false}
            icon={SvgBubbleText}
          />
        </CurrentUrl>
      ),
    })),
  ].sort((a, b) => b.time - a.time);
  if (pins.length === 0) return null;
  return (
    <SidebarLayouts.Section title={t("appSidebar.pinned.title")}>
      {pins.map((pin) => pin.row)}
    </SidebarLayouts.Section>
  );
}
