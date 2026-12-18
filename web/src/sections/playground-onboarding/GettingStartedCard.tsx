"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  LineItemButton,
  ProgressRing,
  ShadowDiv,
  Text,
} from "@opal/components";
import {
  SvgArrowRight,
  SvgCheckCircle,
  SvgChevronDown,
  SvgChevronUp,
  SvgCircle,
  SvgSparkle,
} from "@opal/icons";
import { Content, ContentIndent, Section, toast } from "@opal/layouts";
import { type LinkProps, useNavigation } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  CHECKLIST_TASK_TEMPLATES,
  type ChecklistStep,
  type ChecklistStepId,
} from "@/lib/playground-onboarding/checklist";
import type { GettingStarted } from "@/lib/playground-onboarding/hooks";
import { newScheduledTaskFromTemplateHref } from "@/lib/scheduledTasks/paths";
import { useNewSessionLink, useWindowHomes } from "@/lib/sidebar/hooks";
import { useUser } from "@/providers/UserProvider";

/** When `"true"`, the card shows its header only, in this browser. */
export const COLLAPSED_STORAGE_KEY = "onyx:gettingStartedCollapsed";

function readCollapsed(): boolean {
  try {
    return window.localStorage.getItem(COLLAPSED_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

function writeCollapsed(collapsed: boolean): void {
  try {
    window.localStorage.setItem(COLLAPSED_STORAGE_KEY, String(collapsed));
  } catch {
    // Storage is blocked; the card stays as it is for this visit.
  }
}

interface GettingStartedCardProps {
  progress: GettingStarted;
}

/** At the bottom of the Chats panel: the creator's getting-started steps.
 * Each open step links to the page where it is done. */
export default function GettingStartedCard({
  progress,
}: GettingStartedCardProps) {
  const t = useTranslations("onboarding.playground.checklist");
  const tOnboarding = useTranslations("onboarding.playground");
  const navigation = useNavigation();
  const homes = useWindowHomes();
  const newSessionLink = useNewSessionLink();
  const { user } = useUser();
  const [collapsed, setCollapsed] = useState(readCollapsed);
  const { useCase } = progress;

  function hide() {
    progress.hide().catch(() => toast.error(tOnboarding("saveFailed.error")));
  }

  function toggle() {
    writeCollapsed(!collapsed);
    setCollapsed(!collapsed);
  }

  const links: Record<ChecklistStepId, LinkProps> = {
    source: navigation.linkTo(ADMIN_ROUTES.CONNECTORS.path),
    question: homes.chat,
    file: newSessionLink(t(`steps.file.prompt.${useCase}`)),
    agent: navigation.linkTo("/app/customize/agents"),
    scheduledTask: navigation.linkTo(
      newScheduledTaskFromTemplateHref(CHECKLIST_TASK_TEMPLATES[useCase])
    ),
    invite: navigation.linkTo(ADMIN_ROUTES.USERS.path),
  };
  const hints: Record<ChecklistStepId, string> = {
    source: t("steps.source.hint"),
    question: t(`steps.question.hint.${useCase}`),
    file: t(`steps.file.hint.${useCase}`),
    agent: t(`steps.agent.hint.${useCase}`),
    scheduledTask: t(`steps.scheduledTask.hint.${useCase}`),
    invite: t("steps.invite.hint", {
      domain: user?.email.split("@")[1] ?? "",
    }),
  };

  function row(step: ChecklistStep) {
    const title = t(`steps.${step.id}.title`);
    if (step.done) {
      // The inset of an open row, so the icons line up.
      return (
        <Section key={step.id} padding={2} alignItems="stretch" height="auto">
          <Content
            font="main-ui-body"
            icon={SvgCheckCircle}
            color="success"
            titleColor="text-03"
            title={title}
          />
          <span className="sr-only">{t("stepDone")}</span>
        </Section>
      );
    }
    const current = step.id === progress.current;
    const button = (
      <LineItemButton
        key={step.id}
        {...links[step.id]}
        icon={SvgCircle}
        font={current ? "main-ui-action" : "main-ui-body"}
        title={title}
        description={current ? hints[step.id] : undefined}
        rightChildren={
          current ? (
            <SvgArrowRight size={14} className="stroke-text-03" />
          ) : undefined
        }
      />
    );
    if (step.id !== "question" || !progress.stillIndexing) return button;
    // While the first source indexes, an agent can be made already.
    const agent = t(`agentName.${useCase}`);
    return (
      <Section key={step.id} gap={0.25} alignItems="stretch" height="auto">
        {button}
        {/* The row's own inset, then its icon's. */}
        <div className="ms-2">
          <ContentIndent font="main-ui-body">
            <Section gap={0.5} alignItems="start" height="auto">
              <Text as="p" font="secondary-body" color="text-03">
                {t("indexing.note", { agent })}
              </Text>
              <Button
                size="sm"
                prominence="secondary"
                icon={SvgSparkle}
                {...navigation.linkTo("/app/customize/agents")}
              >
                {t("indexing.build.label", { agent })}
              </Button>
            </Section>
          </ContentIndent>
        </div>
      </Section>
    );
  }

  const allDone = (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <Content
        font="main-ui-action"
        icon={SvgCheckCircle}
        color="success"
        titleColor="text-05"
        title={t("done.title")}
        description={t("done.description")}
      />
      <Section alignItems="end" height="auto">
        <Button size="sm" prominence="tertiary" onClick={hide}>
          {t("done.hide.label")}
        </Button>
      </Section>
    </Section>
  );
  // Capped, so a short window keeps room for the chat list.
  const steps = (
    <ShadowDiv variant="mask" className="max-h-[40vh]">
      <Section gap={0.25} alignItems="stretch" height="auto">
        {progress.steps.map(row)}
      </Section>
    </ShadowDiv>
  );

  return (
    <Card rounding={3} padding={2} border="solid" data-testid="GettingStarted">
      <Section gap={0.5} alignItems="stretch" height="auto">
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
            <ProgressRing
              value={progress.done}
              max={progress.total}
              size={18}
              aria-hidden
            />
            <Text font="main-ui-action" color="text-05">
              {t("title")}
            </Text>
            <Text font="secondary-body" color="text-03">
              {t("progressShort", {
                done: progress.done,
                total: progress.total,
              })}
            </Text>
          </Section>
          <Button
            prominence="tertiary"
            size="sm"
            icon={collapsed ? SvgChevronUp : SvgChevronDown}
            aria-label={t(
              collapsed ? "expand.ariaLabel" : "collapse.ariaLabel"
            )}
            aria-expanded={!collapsed}
            onClick={toggle}
          />
        </Section>
        {!collapsed && (progress.current === null ? allDone : steps)}
      </Section>
    </Card>
  );
}
