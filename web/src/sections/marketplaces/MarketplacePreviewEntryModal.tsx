"use client";

import { useTranslations } from "next-intl";
import { Button, Modal, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgBlocks } from "@opal/icons";
import type { MarketplacePreviewEntry } from "@/lib/marketplaces/types";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import PluginWarningList from "@/sections/plugins/PluginWarningList";
import PreviewSection from "@/sections/plugins/PreviewSection";

/** The entry has more than its row of the confirm table shows. */
export function hasPreviewDetails(entry: MarketplacePreviewEntry): boolean {
  return (
    entry.skills.length > 0 ||
    entry.needs.length > 0 ||
    entry.source !== null ||
    entry.warnings.length > 0
  );
}

interface MarketplacePreviewEntryModalProps {
  entry: MarketplacePreviewEntry;
  /** The line under the name in the entry's row, in full. */
  description?: string;
  onClose: () => void;
}

export default function MarketplacePreviewEntryModal({
  entry,
  description,
  onClose,
}: MarketplacePreviewEntryModalProps) {
  const t = useTranslations("plugins.marketplaces.preview");
  const sections = useTranslations("plugins.upload.sections");
  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="md" maxHeight="85dvh">
        <Modal.Header
          icon={SvgBlocks}
          title={entry.key}
          description={description}
        />
        <Modal.Body>
          <Section gap={4} alignItems="stretch" height="auto">
            {entry.skills.length > 0 && (
              <PreviewSection
                title={sections("skills", { count: entry.skills.length })}
              >
                <Text as="p" font="secondary-body" color="text-03">
                  {entry.skills.map((skill) => skill.name).join(", ")}
                </Text>
              </PreviewSection>
            )}
            {entry.needs.length > 0 && (
              <PreviewSection
                title={sections("integrations", { count: entry.needs.length })}
              >
                <PluginNeedList
                  needs={entry.needs}
                  interactive={false}
                  embedded
                />
              </PreviewSection>
            )}
            {entry.source !== null && (
              <Text as="p" font="secondary-body" color="text-03">
                {t("remoteSource", { repository: entry.source })}
              </Text>
            )}
            {entry.warnings.length > 0 && (
              <PreviewSection title={t("skippedByOnyx")}>
                <PluginWarningList warnings={entry.warnings} />
              </PreviewSection>
            )}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Button onClick={onClose}>{t("close")}</Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
