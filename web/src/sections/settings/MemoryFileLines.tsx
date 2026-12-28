"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  BadgeButton,
  CompactMarkdown,
  type CompactMarkdownProps,
  LineItemButton,
  Popover,
  Text,
} from "@opal/components";
import { SvgBubbleText } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import type { MemoryFile, MemoryLineSources } from "@/lib/types";

interface LineSourcesProps {
  sources: MemoryLineSources;
  onOpenChat: () => void;
}

/** A line's source count; it opens when the line was added and its chats. */
function LineSources({ sources, onOpenChat }: LineSourcesProps) {
  const t = useTranslations("settings.memory.sources");
  const format = useFormatter();
  const navigation = useNavigation();
  const [open, setOpen] = useState(false);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Popover.Anchor asChild>
        <span>
          <BadgeButton
            title={String(sources.chats.length + (sources.dream ? 1 : 0))}
            tooltip={t("label")}
            onClick={() => setOpen(!open)}
          />
        </span>
      </Popover.Anchor>
      <Popover.Content align="end" width={60} padding={1} gap={0.5}>
        <Text as="p" font="secondary-body" color="text-03">
          {t("added", {
            date: format.dateTime(new Date(sources.added_at), {
              dateStyle: "medium",
            }),
          })}
        </Text>
        {sources.chats.map((chat) => (
          <LineItemButton
            key={chat.id}
            icon={SvgBubbleText}
            title={chat.title || t("untitled")}
            titleMaxLines={1}
            onClick={() => {
              onOpenChat();
              navigation.go(`/app?${SEARCH_PARAM_NAMES.CHAT_ID}=${chat.id}`);
            }}
          />
        ))}
        {sources.dream && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("dream")}
          </Text>
        )}
      </Popover.Content>
    </Popover>
  );
}

const MEMORY_LINK = "#memory/";

/** `[[travel]]` as a Markdown link to travel.md. */
function withFileLinks(line: string): string {
  return line.replace(/\[\[([^\]]+)\]\]/g, (_match, path: string) => {
    // Files are stored without the /memories/ folder that Claude's paths use.
    const file = path.replace(/^\/?memories\//, "").replace(/^\//, "");
    return `[${path}](${MEMORY_LINK}${file.endsWith(".md") ? file : `${file}.md`})`;
  });
}

interface MemoryFileLinesProps {
  file: MemoryFile;
  /** Opens another memory file that the file links to. */
  onOpenFile: (path: string) => void;
  /** Called before a source link opens its chat, e.g. to close a modal. */
  onOpenChat: () => void;
}

/** A memory file, one line per row, each with its sources when known. */
export default function MemoryFileLines({
  file,
  onOpenFile,
  onOpenChat,
}: MemoryFileLinesProps) {
  const byLine = new Map(file.sources.map((s) => [s.line, s]));
  const components: CompactMarkdownProps["components"] = {
    a: ({ children, href }) => {
      const path = href?.startsWith(MEMORY_LINK)
        ? href.slice(MEMORY_LINK.length)
        : null;
      if (path === null) return <>{children}</>;
      return (
        <span
          role="link"
          tabIndex={0}
          className="text-link hover:text-link-hover cursor-pointer underline underline-offset-2"
          onClick={() => onOpenFile(path)}
          onKeyDown={(event) => event.key === "Enter" && onOpenFile(path)}
        >
          {children}
        </span>
      );
    },
  };
  return (
    <Section gap={0.25} alignItems="stretch" height="auto">
      {file.content
        .split("\n")
        .filter((line) => line.trim())
        .map((line, index) => {
          // Only entries cite their chats; headings do not.
          const sources = line.startsWith("- ") ? byLine.get(line) : undefined;
          return (
            <Section
              key={index}
              flexDirection="row"
              alignItems="center"
              justifyContent="start"
              gap={0.5}
              height="auto"
            >
              <CompactMarkdown components={components}>
                {withFileLinks(line)}
              </CompactMarkdown>
              {sources && (sources.chats.length > 0 || sources.dream) && (
                <LineSources sources={sources} onOpenChat={onOpenChat} />
              )}
            </Section>
          );
        })}
    </Section>
  );
}
