"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputTypeIn,
  LineItemButton,
  Popover,
  Text,
} from "@opal/components";
import { SvgChevronRight, SvgLink } from "@opal/icons";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useFocusOnMount, useHoverPopover } from "@opal/hooks";
import { useNavigation } from "@opal/navigation";
import { useAppPosition } from "@/lib/navigation/hooks";
import type { AgentChatIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import { customizeTabHref } from "@/lib/customize/paths";
import { useIntegrationDescription } from "@/lib/customize/hooks";

export interface ChatIntegrationsPopoverProps {
  agentId: number;
  toolConfiguration: ToolConfigurationHandle;
  /** The integrations a chat of the agent uses for the user. */
  catalog: AgentChatIntegrations;
  disabled?: boolean;
  onBrowse: () => void;
  /** A click on a row: mentions the integration in the message. */
  onPick: (integration: MemberIntegration) => void;
}

/** The connected integrations that a chat of the agent uses. A click
 * mentions one in the message. Customize turns an integration on or off; a
 * chat has no switch of its own. */
export default function ChatIntegrationsPopover({
  agentId,
  toolConfiguration,
  catalog,
  disabled = false,
  onBrowse,
  onPick,
}: ChatIntegrationsPopoverProps) {
  const t = useTranslations("plugins.chat.popover");
  const { integrations, isLoading, error, refresh } = catalog;
  const appPosition = useAppPosition();
  const navigation = useNavigation();
  const describe = useIntegrationDescription();
  const { open, changeOpen, focusSearch, triggerProps, contentProps } =
    useHoverPopover(disabled);
  const [search, setSearch] = useState("");
  if (!open && search) setSearch("");
  const focusOnMount = useFocusOnMount<HTMLInputElement>(focusSearch);
  const matching = integrations.filter(
    (integration) =>
      integration.status.state === "connected" &&
      integration.name.toLocaleLowerCase().includes(search.toLocaleLowerCase())
  );
  const browseLink = navigation.linkTo(customizeTabHref("integrations"));

  function handleBrowse(event: React.MouseEvent<HTMLElement>) {
    if (appPosition.chat() === null) {
      toolConfiguration.handOffToNewChatWith(agentId, appPosition.project());
    }
    changeOpen(false);
    onBrowse();
    browseLink.onClick(event);
  }

  function row(integration: MemberIntegration) {
    return (
      <LineItemButton
        font="main-ui-action"
        key={integration.id}
        title={integration.name}
        titleMaxLines={1}
        description={describe(integration)}
        descriptionMaxLines={1}
        icon={SvgLink}
        padding={0}
        rounding={2}
        disabled={disabled}
        onClick={() => {
          changeOpen(false);
          onPick(integration);
        }}
      />
    );
  }

  return (
    <Popover open={open} onOpenChange={changeOpen}>
      <Popover.Trigger asChild>
        <LineItemButton
          font="main-ui-action"
          {...triggerProps}
          disabled={disabled}
          icon={SvgLink}
          title={t("trigger.label")}
          rounding={2}
          interaction={open ? "hover" : "rest"}
          aria-label={t("trigger.label")}
          rightChildren={
            <Section
              width={1.5}
              height={1.5}
              justifyContent="center"
              alignItems="center"
            >
              <SvgChevronRight size={16} />
            </Section>
          }
          onClick={(event) => {
            event.preventDefault();
            changeOpen(true);
          }}
        />
      </Popover.Trigger>
      <Popover.Content
        {...contentProps}
        width={60}
        aria-label={t("trigger.label")}
      >
        <Popover.Menu
          gap={1}
          footer={
            <LineItemButton
              font="main-ui-action"
              title={t("browse.label")}
              icon={SvgLink}
              href={browseLink.href}
              onClick={handleBrowse}
              padding={0}
              rounding={2}
            />
          }
        >
          {[
            <InputTypeIn
              key="search"
              ref={focusOnMount}
              icon="search"
              variant="internal"
              value={search}
              placeholder={t("search.placeholder")}
              aria-label={t("search.placeholder")}
              onChange={(event) => setSearch(event.target.value)}
            />,
            isLoading && (
              <Section
                key="loading"
                role="status"
                flexDirection="row"
                justifyContent="start"
                height="auto"
                gap={2}
                padding={2}
              >
                <IconLoader size={16} />
                <Text font="secondary-body" color="text-03">
                  {t("loading")}
                </Text>
              </Section>
            ),
            error && (
              <Section
                key="error"
                role="alert"
                alignItems="start"
                height="auto"
                gap={2}
                padding={2}
              >
                <Text font="secondary-body" color="status-error-05">
                  {t("loadError")}
                </Text>
                <Button
                  size="sm"
                  prominence="secondary"
                  onClick={() => void refresh()}
                >
                  {t("retry.label")}
                </Button>
              </Section>
            ),
            ...matching.map(row),
            !isLoading && !error && matching.length === 0 && (
              <Section key="empty" alignItems="start" height="auto" padding={2}>
                <Text font="secondary-body" color="text-03">
                  {t(search ? "searchEmpty" : "empty")}
                </Text>
              </Section>
            ),
          ]}
        </Popover.Menu>
      </Popover.Content>
    </Popover>
  );
}
