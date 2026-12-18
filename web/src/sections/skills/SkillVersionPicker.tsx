"use client";

import type { SkillVersionResponse } from "@onyx-ai/shared/api";
import { useTranslations } from "next-intl";
import { Button, Dropdown } from "@opal/components";
import { SvgChevronDown } from "@opal/icons";
import type { SkillVersionActions } from "@/sections/skills/useSkillVersionActions";

interface SkillVersionPickerProps {
  versions: readonly SkillVersionResponse[];
  shown: Pick<SkillVersionResponse, "id" | "version_number">;
  /** The current version, which the button marks. */
  currentVersionId: string | null;
  /** A reader's version, which the button marks when it is not the current
   * one. */
  runsVersionId?: string | null;
  labels: Pick<SkillVersionActions, "badges" | "details">;
  onPick: (versionId: string) => void;
}

/** A button with the shown version of a skill or plugin. It lists the
 * versions, each with its badges and details, to pick another. */
export default function SkillVersionPicker({
  versions,
  shown,
  currentVersionId,
  runsVersionId = null,
  labels,
  onPick,
}: SkillVersionPickerProps) {
  const t = useTranslations("customize.skillPage.contents");
  const versionsCopy = useTranslations("skills.modals.versions");
  return (
    <Dropdown align="start" width={80}>
      <Dropdown.Trigger asChild>
        <Button
          prominence="secondary"
          rightIcon={SvgChevronDown}
          aria-label={t("versionPicker")}
        >
          {shown.id === runsVersionId && runsVersionId !== currentVersionId
            ? t("yoursVersion", { number: shown.version_number })
            : shown.id === currentVersionId
              ? t("currentVersion", { number: shown.version_number })
              : versionsCopy("versionLabel", { number: shown.version_number })}
        </Button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("versionPicker")}
        items={versions.map((version) => ({
          kind: "option" as const,
          value: version.id,
          title: versionsCopy("versionLabel", {
            number: version.version_number,
          }),
          tag: labels.badges(version),
          description: labels.details(version),
        }))}
        value={shown.id}
        onSelect={(option) => onPick(option.value)}
      />
    </Dropdown>
  );
}
