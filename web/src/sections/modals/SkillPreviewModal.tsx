"use client";

import type { RichStr } from "@opal/types";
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

interface SkillPreviewContentProps extends Omit<
  SkillPreviewModalProps,
  "open"
> {
  closeLabel?: string | RichStr;
}

type SkillPreviewDetailsProps = Pick<
  SkillPreviewModalProps,
  "skillId" | "unavailableReason"
>;

interface SkillInstructionsPanelProps {
  instructionsMarkdown: string;
  /** Shown in a folded Frontmatter section above the instructions. */
  frontmatter?: { name: string; description: string };
  /** Shows an edit button that calls this. */
  onEdit?: () => void;
  /** Shows the edit button disabled, with this reason as its tooltip. */
  editDisabledReason?: string;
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
    ? `name: ${frontmatter.name}\ndescription: ${frontmatter.description}`
    : null;
  const fullText = frontmatterText
    ? `---\n${frontmatterText}\n---\n\n${instructionsMarkdown}`
    : instructionsMarkdown;

  return (
    <Card padding={4} rounding={4} border="solid">
      {/* The toolbar sits over the top end corner, so the text starts at the top. */}
      <div className="relative">
        <div className="absolute end-0 top-0 z-[1]">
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
        </div>
        <Section gap={3} height="auto" alignItems="stretch">
          {frontmatterText &&
            !source && (
              // As tall as the toolbar beside it, so the text starts below both.
              <Section
                alignItems="start"
                justifyContent="center"
                height="auto"
                minHeight={1.875}
              >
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
              </Section>
            )}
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
      </div>
    </Card>
  );
}

export function SkillPreviewDetails({
  skillId,
  unavailableReason = null,
}: SkillPreviewDetailsProps) {
  const t = useTranslations("skills.modals");
  const swrKey = skillId ? SWR_KEYS.userSkillPreview(skillId) : null;
  const {
    data: preview,
    error,
    isLoading,
  } = useSWR<SkillPreview>(swrKey, errorHandlingFetcher);
  const instructionsMarkdown =
    preview?.instructions_markdown || t("preview.noInstructions.message");
  const createdBy =
    preview?.source === "builtin" ? "Onyx" : preview?.author_email;

  return (
    <>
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
    </>
  );
}

export function SkillPreviewContent({
  skillId,
  fallbackTitle,
  unavailableReason = null,
  onClose,
  closeLabel,
}: SkillPreviewContentProps) {
  const t = useTranslations("skills.modals");
  const { data: preview } = useSWR<SkillPreview>(
    skillId ? SWR_KEYS.userSkillPreview(skillId) : null,
    errorHandlingFetcher
  );
  return (
    <>
      <Modal.Header
        icon={SvgBlocks}
        title={preview?.name ?? fallbackTitle ?? t("preview.fallbackTitle")}
        description={preview?.description}
        onClose={onClose}
      />
      <Modal.Body>
        <SkillPreviewDetails
          skillId={skillId}
          unavailableReason={unavailableReason}
        />
      </Modal.Body>
      <Modal.Footer>
        <Button onClick={onClose}>
          {closeLabel ?? t("preview.closeButton.label")}
        </Button>
      </Modal.Footer>
    </>
  );
}

export default function SkillPreviewModal({
  open,
  ...props
}: SkillPreviewModalProps) {
  return (
    <Modal open={open} onOpenChange={(isOpen) => !isOpen && props.onClose()}>
      <Modal.Content width="lg" height="lg">
        <SkillPreviewContent {...props} />
      </Modal.Content>
    </Modal>
  );
}
