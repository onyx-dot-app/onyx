"use client";

import type { Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, Tag, type DropdownMenuItem } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgClock, SvgMoreHorizontal, SvgSparkle } from "@opal/icons";
import type { AppLinkProps } from "@/lib/navigation/hooks";
import { LibraryTabActions } from "@/sections/library/LibraryTabActions";

interface VersionChipProps {
  chipRef: Ref<HTMLButtonElement>;
  newest: number;
  /** The older version on screen, or null for the newest. */
  olderVersion: number | null;
  onClick: () => void;
}

function VersionChip({
  chipRef,
  newest,
  olderVersion,
  onClick,
}: VersionChipProps) {
  const t = useTranslations("library.file.chip");
  const older = olderVersion !== null;
  return (
    <Tag
      ref={chipRef}
      data-testid="library-version-chip"
      title={
        older
          ? t("older", { version: olderVersion, newest })
          : t("version", { version: newest })
      }
      icon={older ? SvgClock : undefined}
      iconColor={older ? "warning" : undefined}
      tooltip={t("tooltip")}
      onClick={onClick}
    />
  );
}

interface LibraryFileHeaderProps extends Omit<VersionChipProps, "onClick"> {
  onOpenVersions: () => void;
  /** Left out, the Ask Onyx button is not shown. */
  askOnyxLink?: AppLinkProps;
  menu: DropdownMenuItem[];
  /** A full-screen drawer covers the page and these actions. */
  covered: boolean;
}

/**
 * The open file's version chip and actions, at the end of the tab strip: the
 * file's tab has its name, so the file has no header bar of its own.
 */
export default function LibraryFileHeader({
  onOpenVersions,
  askOnyxLink,
  menu,
  covered,
  ...chip
}: LibraryFileHeaderProps) {
  const t = useTranslations("library.file");
  return (
    <LibraryTabActions>
      <Section
        data-testid="library-file-header"
        flexDirection="row"
        justifyContent="end"
        gap={1}
        width="fit"
        height="auto"
        // The strip ends 0.5rem from the edge; this makes it 1rem.
        className="me-2"
        inert={covered}
      >
        <VersionChip {...chip} onClick={onOpenVersions} />
        {askOnyxLink && (
          <Button
            prominence="tertiary"
            size="sm"
            icon={SvgSparkle}
            {...askOnyxLink}
          >
            {t("askOnyx")}
          </Button>
        )}
        <Dropdown align="end">
          <Dropdown.Trigger asChild>
            <Button
              prominence="tertiary"
              size="sm"
              icon={SvgMoreHorizontal}
              aria-label={t("menu.label")}
              tooltip={t("menu.label")}
            />
          </Dropdown.Trigger>
          <Dropdown.Data
            label={t("menu.label")}
            maxHeight="none"
            items={menu}
          />
        </Dropdown>
      </Section>
    </LibraryTabActions>
  );
}
