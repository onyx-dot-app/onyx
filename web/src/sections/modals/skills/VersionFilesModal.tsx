"use client";

import { useTranslations } from "next-intl";
import { BasicModalFooter, Button, Modal } from "@opal/components";
import { SvgBlocks, SvgDownload } from "@opal/icons";
import { Section } from "@opal/layouts";
import { downloadPluginVersion } from "@/lib/skills/api";
import type { SkillVersion } from "@/lib/skills/types";
import { useVersionFiles } from "@/sections/skills/VersionFiles";

interface VersionFilesModalProps {
  pluginId: string;
  name: string;
  version: SkillVersion;
  /** The current version, to show what `version` changes from it. Left out,
   * the dialog shows the files of `version`. */
  compareWith?: SkillVersion;
  onClose: () => void;
}

/** The files of one version of a skill or plugin, or its changes from the
 * current version. */
export default function VersionFilesModal({
  pluginId,
  name,
  version,
  compareWith,
  onClose,
}: VersionFilesModalProps) {
  const t = useTranslations("skills.modals.versions.files");
  const reviewCopy = useTranslations("skills.reviewRequests");
  const files = useVersionFiles({
    pluginId,
    versionId: version.id,
    compare: compareWith
      ? { kind: "version", versionId: compareWith.id }
      : null,
    rendered: !compareWith,
  });
  const compared = compareWith && {
    number: version.version_number,
    current: compareWith.version_number,
  };
  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="xl" height="full">
        <Modal.Header
          icon={SvgBlocks}
          title={
            compared
              ? t("compareTitle", compared)
              : t("title", { name, number: version.version_number })
          }
          description={compared && t("compareDescription", compared)}
          onClose={onClose}
        />
        <Modal.Body height="full" gap={2} alignItems="stretch">
          <Section flexDirection="row" justifyContent="end" height="auto">
            {files.controls}
          </Section>
          {files.node}
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            left={
              <Button
                prominence="tertiary"
                icon={SvgDownload}
                onClick={() => downloadPluginVersion(pluginId, name, version)}
              >
                {reviewCopy("download")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
