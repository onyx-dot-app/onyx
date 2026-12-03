"use client";

import { richNodes } from "@opal/utils";
import { IconLoader } from "@opal/loaders";
import { useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import {
  Button,
  Card,
  CompactMarkdown,
  CopyButton,
  MessageCard,
  Text,
  TextButton,
  Modal,
} from "@opal/components";
import {
  SvgBlocks,
  SvgChevronDown,
  SvgChevronRight,
  SvgCode,
  SvgEdit,
} from "@opal/icons";
import { CardGrid, Section } from "@opal/layouts";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SkillPreview } from "@/lib/skills/types";

interface SkillPreviewModalProps {
  open: boolean;
  skillId: string | null;
  fallbackTitle?: string;
  unavailableReason?: string | null;
  onClose: () => void;
}

interface SkillInstructionsPanelProps {
  instructionsMarkdown: string;
  /** Shown in a folded Frontmatter section above the instructions. */
  frontmatter?: { name: string; description: string };
  /** Shows an edit button that calls this. */
  onEdit?: () => void;
  /** Shows the edit button disabled, with this reason as its tooltip. */
  editDisabledReason?: string;
}

/** A plain YAML scalar when YAML reads it back as the same string, else a
 * JSON string, which YAML also reads. Numbers, dates, booleans and null are
 * quoted so they stay strings. */
function yamlScalar(value: string): string {
  return value === "" ||
    /[:#\n"'\\]|^[\s\-?{}[\],&*!|>%@`.+\d]|\s$/.test(value) ||
    /^(true|false|yes|no|on|off|y|n|null|~)$/i.test(value)
    ? JSON.stringify(value)
    : value;
}

/** A SKILL.md: folded frontmatter, then the instructions rendered, with copy,
 * source and edit buttons. */
export function SkillInstructionsPanel({
  instructionsMarkdown,
  frontmatter,
  onEdit,
  editDisabledReason,
}: SkillInstructionsPanelProps) {
  const t = useTranslations("skills.modals.preview.instructions");
  const [source, setSource] = useState(false);
  const [frontmatterOpen, setFrontmatterOpen] = useState(false);
  const frontmatterText = frontmatter
    ? `name: ${yamlScalar(frontmatter.name)}\ndescription: ${yamlScalar(frontmatter.description)}`
    : null;
  const fullText = frontmatterText
    ? `---\n${frontmatterText}\n---\n\n${instructionsMarkdown}`
    : instructionsMarkdown;

  return (
    <Card padding={4} rounding={4} border="solid">
      <Section gap={3} height="auto" alignItems="stretch">
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          height="auto"
          gap={2}
        >
          <Section width="fit" height="auto">
            {frontmatterText && !source && (
              <TextButton
                passive
                aria-expanded={frontmatterOpen}
                onClick={() => setFrontmatterOpen(!frontmatterOpen)}
              >
                {richNodes(
                  <>
                    {t("frontmatter")}
                    {frontmatterOpen ? (
                      <SvgChevronDown
                        size={14}
                        className="ms-1 inline align-[-2px]"
                      />
                    ) : (
                      <SvgChevronRight
                        size={14}
                        className="ms-1 inline align-[-2px]"
                      />
                    )}
                  </>
                )}
              </TextButton>
            )}
          </Section>
          <Section width="fit" height="auto">
            <Card padding={0.5} rounding={3} border="solid">
              <Section
                flexDirection="row"
                width="auto"
                height="auto"
                gap={0.25}
              >
                <CopyButton size="sm" getCopyText={() => fullText} />
                <Button
                  size="sm"
                  prominence="tertiary"
                  icon={SvgCode}
                  aria-pressed={source}
                  interaction={source ? "hover" : undefined}
                  tooltip={source ? t("rendered") : t("source")}
                  aria-label={source ? t("rendered") : t("source")}
                  onClick={() => setSource(!source)}
                />
                {(onEdit || editDisabledReason) && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgEdit}
                    disabled={!onEdit}
                    tooltip={editDisabledReason ?? t("edit")}
                    aria-label={t("edit")}
                    onClick={onEdit}
                  />
                )}
              </Section>
            </Card>
          </Section>
        </Section>
        {source ? (
          <pre className="m-0 whitespace-pre-wrap wrap-break-word font-mono text-xs leading-5 text-text-04">
            {fullText}
          </pre>
        ) : (
          <>
            {frontmatterText && frontmatterOpen && (
              <pre className="m-0 whitespace-pre-wrap wrap-break-word font-mono text-xs leading-5 text-text-03">
                {frontmatterText}
              </pre>
            )}
            <CompactMarkdown>{instructionsMarkdown}</CompactMarkdown>
          </>
        )}
      </Section>
    </Card>
  );
}

export default function SkillPreviewModal({
  open,
  skillId,
  fallbackTitle,
  unavailableReason = null,
  onClose,
}: SkillPreviewModalProps) {
  const t = useTranslations("skills.modals");
  const {
    data: preview,
    error,
    isLoading,
  } = useSWR<SkillPreview>(
    open && skillId ? SWR_KEYS.userSkillPreview(skillId) : null,
    errorHandlingFetcher
  );
  const instructionsMarkdown =
    preview?.instructions_markdown || t("preview.noInstructions.message");
  const createdBy =
    preview?.source === "builtin" ? "Onyx" : preview?.author_email;

  return (
    <Modal open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <Modal.Content width="lg" height="lg">
        <Modal.Header
          icon={SvgBlocks}
          title={preview?.name ?? fallbackTitle ?? t("preview.fallbackTitle")}
          description={preview?.description}
          onClose={onClose}
        />
        <Modal.Body>
          {isLoading && (
            <Section height="auto" className="min-h-40">
              <IconLoader />
            </Section>
          )}

          {error && !isLoading && (
            <MessageCard
              outerPadding={1}
              innerPadding={1}
              variant="error"
              title={t("preview.loadError.title")}
              description={t("preview.loadError.description")}
            />
          )}

          {preview && !isLoading && !error && (
            <Section gap={4} height="auto" alignItems="stretch">
              {unavailableReason && (
                <MessageCard
                  outerPadding={1}
                  innerPadding={1}
                  variant="warning"
                  title={t("preview.unavailable.title")}
                  description={unavailableReason}
                />
              )}

              <CardGrid>
                {createdBy && (
                  <Section height="auto" gap={1} alignItems="stretch">
                    <Text font="main-ui-action" color="text-05">
                      {t("preview.metadata.createdBy.label")}
                    </Text>
                    <Text font="main-ui-body" color="text-04">
                      {createdBy}
                    </Text>
                  </Section>
                )}
              </CardGrid>

              <SkillInstructionsPanel
                key={skillId}
                instructionsMarkdown={instructionsMarkdown}
              />
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button onClick={onClose}>{t("preview.closeButton.label")}</Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
