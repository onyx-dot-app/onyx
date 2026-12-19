"use client";

import { useRef } from "react";
import { useTranslations } from "next-intl";
import { InputTypeIn, Text } from "@opal/components";
import { useHotkey } from "@opal/hooks";
import useBrowserInfo from "@/hooks/useBrowserInfo";
import { LIBRARY_SEARCH_HOTKEY } from "@/lib/library/constants";
import { formatHotkey, isModalOpen } from "@/lib/shortcuts/utils";

interface LibraryHomeSearchProps {
  value: string;
  onChange: (value: string) => void;
}

/**
 * The Library home's name search. Ctrl+P (⌘P on macOS) focuses it while the
 * home is shown; Escape clears it.
 */
export default function LibraryHomeSearch({
  value,
  onChange,
}: LibraryHomeSearchProps) {
  const t = useTranslations("library.home");
  const tSidebar = useTranslations("sidebar");
  const { isMac } = useBrowserInfo();
  const inputRef = useRef<HTMLInputElement>(null);

  useHotkey(LIBRARY_SEARCH_HOTKEY, () => inputRef.current?.focus(), {
    whileTyping: true,
    shouldHandle: () => !isModalOpen(),
  });

  const hint = formatHotkey(LIBRARY_SEARCH_HOTKEY, isMac, {
    ctrl: tSidebar("chatSearch.keys.ctrl"),
    alt: tSidebar("chatSearch.keys.alt"),
    shift: tSidebar("chatSearch.keys.shift"),
  });

  return (
    <InputTypeIn
      ref={inputRef}
      icon="search"
      placeholder={t("searchPlaceholder")}
      aria-label={t("searchPlaceholder")}
      data-testid="library-home-search"
      value={value}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || value === "") return;
        event.preventDefault();
        onChange("");
      }}
      clearButton
      rightChildren={
        value === "" ? (
          <Text font="secondary-body" color="text-03">
            {hint}
          </Text>
        ) : undefined
      }
    />
  );
}
