"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputCheckbox,
  Modal,
  SelectCard,
  Text,
} from "@opal/components";
import { SvgArrowRight, SvgSparkle } from "@opal/icons";
import { ContentAction, Section, toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import {
  clearNewAgentDraft,
  seedNewAgentDraft,
} from "@/lib/agents/newAgentDraft";
import {
  guidedAgentDraft,
  guidedAgentEditorHref,
  guidedAgentTemplates,
  guidedAgentUseCase,
  type GuidedAgentTemplate,
} from "@/lib/playground-onboarding/agentTemplates";
import { useGuidedAgentPicker } from "@/lib/playground-onboarding/hooks";
import CustomAgentAvatar from "@/refresh-components/avatars/CustomAgentAvatar";

const DONT_SHOW_AGAIN_ID = "guided-agent-picker-dont-show-again";
const DONT_SHOW_AGAIN_LABEL_ID = `${DONT_SHOW_AGAIN_ID}-label`;

/** On the Agents page: the playground creator picks one of three agents made
 * for their use case, and the agent editor opens filled in with it. */
export default function GuidedAgentPicker() {
  const t = useTranslations("onboarding.playground");
  const tAgent = useTranslations("onboarding.playground.guidedAgent");
  const navigation = useNavigation();
  const { open, useCase, close } = useGuidedAgentPicker();
  const [dontShowAgain, setDontShowAgain] = useState(false);
  // The picker opens without a trigger, so closing focuses what had focus.
  const focusBeforeOpen = useRef<HTMLElement | null>(null);

  if (!open) return null;

  const templates = guidedAgentTemplates(guidedAgentUseCase(useCase), tAgent);

  function dismiss() {
    close(dontShowAgain).catch(() => toast.error(t("saveFailed.error")));
  }

  function pick(template: GuidedAgentTemplate) {
    seedNewAgentDraft(guidedAgentDraft(template));
    dismiss();
    navigation.go(guidedAgentEditorHref(template.id));
  }

  function startFromScratch() {
    clearNewAgentDraft();
    dismiss();
    navigation.go("/app/agents/create");
  }

  return (
    <Modal open onOpenChange={(isOpen) => !isOpen && dismiss()}>
      <Modal.Content
        width="md"
        data-testid="GuidedAgentPicker"
        onOpenAutoFocus={() => {
          const focused = document.activeElement;
          focusBeforeOpen.current =
            focused instanceof HTMLElement ? focused : null;
        }}
        onCloseAutoFocus={(event) => {
          const target = focusBeforeOpen.current;
          if (!target?.isConnected) return;
          event.preventDefault();
          target.focus();
        }}
      >
        <Modal.Header
          icon={SvgSparkle}
          title={tAgent("picker.title")}
          description={
            useCase
              ? tAgent(`picker.description.${useCase}`)
              : tAgent("picker.description.noAnswer")
          }
          onClose={dismiss}
        />
        <Modal.Body>
          <Section gap={0.5} alignItems="stretch" height="auto">
            {templates.map((template) => (
              <SelectCard
                key={template.id}
                state="empty"
                padding={3}
                rounding={4}
                role="button"
                aria-label={template.name}
                onClick={() => pick(template)}
              >
                <ContentAction
                  font="main-content-emphasis"
                  icon={(props) => (
                    <CustomAgentAvatar
                      iconName={template.icon_name}
                      size={props.size}
                    />
                  )}
                  title={template.name}
                  description={template.description}
                  padding={0.5}
                  rightChildren={
                    <SvgArrowRight size={16} className="stroke-text-02" />
                  }
                />
              </SelectCard>
            ))}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Section
            flexDirection="row"
            justifyContent="between"
            alignItems="center"
            height="auto"
          >
            <Section
              flexDirection="row"
              alignItems="center"
              gap={0.5}
              width="auto"
              height="auto"
            >
              <InputCheckbox
                id={DONT_SHOW_AGAIN_ID}
                aria-labelledby={DONT_SHOW_AGAIN_LABEL_ID}
                checked={dontShowAgain}
                onCheckedChange={setDontShowAgain}
              />
              <label id={DONT_SHOW_AGAIN_LABEL_ID} htmlFor={DONT_SHOW_AGAIN_ID}>
                <Text font="secondary-body" color="text-03">
                  {tAgent("picker.never.label")}
                </Text>
              </label>
            </Section>
            <Button prominence="secondary" onClick={startFromScratch}>
              {tAgent("picker.scratch.label")}
            </Button>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
