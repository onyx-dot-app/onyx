"use client";

import type { ReactNode, Ref } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, Tag, type DropdownMenuItem } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgClock, SvgMoreHorizontal, SvgSparkle } from "@opal/icons";
import type { LibraryCrumb } from "@/lib/library/types";
import type { AppLinkProps } from "@/lib/navigation/hooks";
import LibraryBreadcrumb from "@/sections/library/LibraryBreadcrumb";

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
  trail: LibraryCrumb[];
  myRootId: string | null;
  onOpenVersions: () => void;
  /** Left out, the Ask Onyx button is not shown. */
  askOnyxLink?: AppLinkProps;
  menu: DropdownMenuItem[];
}

interface LibraryFileHeaderBarProps {
  testId?: string;
  children?: ReactNode;
}

/**
 * The file header's bar. Empty, it is the header's placeholder while a file
 * page loads, at the same height.
 */
export function LibraryFileHeaderBar({
  testId,
  children,
}: LibraryFileHeaderBarProps) {
  return (
    <div className="sticky top-10 z-20 shrink-0 border-b border-border-01 bg-background-neutral-00">
      {/* The side margins keep the actions 1rem from the edge. */}
      <Section
        data-testid={testId}
        flexDirection="row"
        justifyContent="between"
        gap={2}
        width="auto"
        height="auto"
        className="mx-4 min-h-[3.25rem]"
      >
        {children}
      </Section>
    </div>
  );
}

/** A file's slim header: the breadcrumb, the version chip and the actions. */
export default function LibraryFileHeader({
  trail,
  myRootId,
  onOpenVersions,
  askOnyxLink,
  menu,
  ...chip
}: LibraryFileHeaderProps) {
  const t = useTranslations("library.file");
  return (
    <LibraryFileHeaderBar testId="library-file-header">
      <Section
        data-testid="library-breadcrumb"
        alignItems="start"
        height="auto"
        grow={1}
      >
        <LibraryBreadcrumb trail={trail} myRootId={myRootId} />
      </Section>
      <Section
        flexDirection="row"
        justifyContent="end"
        gap={2}
        width="fit"
        height="auto"
      >
        <VersionChip {...chip} onClick={onOpenVersions} />
        {askOnyxLink && (
          <Button
            prominence="tertiary"
            size="md"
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
              size="md"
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
    </LibraryFileHeaderBar>
  );
}
