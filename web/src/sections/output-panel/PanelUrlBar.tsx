"use client";

import type { ReactNode } from "react";
import { Button, InputTypeIn, Text, Tooltip } from "@opal/components";
import { SvgRevert } from "@opal/icons";
import { IconLoader } from "@opal/loaders";
import { Section } from "@opal/layouts";

interface PanelUrlBarProps {
  displayUrl?: string;
  // Shown in the pill in place of `displayUrl`, such as a link
  location?: ReactNode;
  searchValue?: string;
  onSearchChange?: (value: string) => void;
  placeholder?: string;
  onSubmit?: () => void;
  // The field's name for assistive technology; the placeholder by default
  inputLabel?: string;
  // Actions before the field, such as back and forward
  leading?: ReactNode;
  // The reload button, after the field; without it, the bar has none
  refresh?: {
    label: string;
    onRefresh?: () => void;
    isRefreshing: boolean;
    isUserRefreshing: boolean;
  };
  // Actions after the location or search field
  children?: ReactNode;
}

/** The row under an output panel's tabs: the location or a search field. */
export function PanelUrlBar({
  displayUrl,
  location,
  searchValue,
  onSearchChange,
  placeholder,
  onSubmit,
  inputLabel,
  leading,
  refresh,
  children,
}: PanelUrlBarProps) {
  const refreshButton = refresh && (
    <Button
      icon={refresh.isUserRefreshing ? IconLoader : SvgRevert}
      prominence="tertiary"
      size="md"
      disabled={
        !refresh.onRefresh || refresh.isRefreshing || refresh.isUserRefreshing
      }
      onClick={refresh.onRefresh}
      tooltip={refresh.label}
      aria-label={refresh.label}
      aria-busy={refresh.isRefreshing || refresh.isUserRefreshing}
    />
  );

  return (
    <div className="h-9 shrink-0 px-3 pb-2">
      {/* md controls sit 2px apart */}
      <Section flexDirection="row" justifyContent="start" gap={0.5}>
        {leading}
        {/* md (28px), as the buttons beside it. The search icon leads. */}
        {onSearchChange ? (
          <div data-testid="url-bar-pill" className="min-w-0 flex-1">
            <InputTypeIn
              size="md"
              icon={onSubmit ? undefined : "search"}
              type={onSubmit ? "url" : "search"}
              // A URL reads left to right; other text keeps the input's "auto"
              dir={onSubmit ? "ltr" : "auto"}
              value={searchValue ?? ""}
              onChange={(event) => onSearchChange(event.target.value)}
              onKeyDown={
                onSubmit &&
                ((event) => {
                  if (event.key !== "Enter" || event.nativeEvent.isComposing)
                    return;
                  event.preventDefault();
                  onSubmit();
                })
              }
              placeholder={placeholder}
              aria-label={inputLabel ?? placeholder}
            />
          </div>
        ) : (
          // The location, in the same chrome as the md field (no border at
          // rest): the text sits 6px in, as the field's text does
          <div
            data-testid="url-bar-pill"
            className="h-7 min-w-0 flex-1 overflow-hidden rounded-08 border border-transparent bg-background-neutral-00 px-1.25"
          >
            <Section flexDirection="row" justifyContent="start" gap={0}>
              {location !== undefined
                ? location
                : displayUrl !== undefined && (
                    <Tooltip tooltip={displayUrl} side="bottom">
                      <div
                        className="min-w-0 flex-1"
                        data-testid="url-text-wrapper"
                      >
                        <Text
                          as="p"
                          dir="ltr"
                          // A browser bar's 14px, as the search field's
                          font="main-ui-body"
                          color="text-03"
                          maxLines={1}
                        >
                          {displayUrl}
                        </Text>
                      </div>
                    </Tooltip>
                  )}
            </Section>
          </div>
        )}
        {refreshButton}
        {children}
      </Section>
    </div>
  );
}
