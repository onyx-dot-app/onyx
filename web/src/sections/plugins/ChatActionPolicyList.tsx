"use client";

import { useEffect, useRef } from "react";

import { useTranslations } from "next-intl";
import { Button, LineItemButton, Popover, Text } from "@opal/components";
import { SvgChevronLeft, SvgRevert, SvgSettings } from "@opal/icons";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import { escapeMarkdown, markdown } from "@opal/utils";
import { integrationHref } from "@/lib/customize/paths";
import {
  useChatActionRows,
  type ChatActionRow,
} from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import PolicyToggle from "@/sections/actions/PolicyToggle";

interface ChatActionPolicyListProps {
  chatSessionId: string;
  integration: MemberIntegration;
  toolConfiguration: ToolConfigurationHandle;
  onBack: () => void;
  /** Called before the footer link leaves the chat. */
  onNavigate: () => void;
}

/** The actions of one integration, each with the policy that applies in this
 * chat. A change applies to this chat only. */
export default function ChatActionPolicyList({
  chatSessionId,
  integration,
  toolConfiguration,
  onBack,
  onNavigate,
}: ChatActionPolicyListProps) {
  const t = useTranslations("plugins.chat.popover");
  // The list replaces the integration list, which held focus, so focus moves
  // to the list.
  const backRef = useRef<HTMLElement>(null);
  useEffect(() => {
    backRef.current?.focus();
  }, []);
  const { rows, isLoading, error, retry, pick, reset } = useChatActionRows(
    chatSessionId,
    integration.id,
    toolConfiguration
  );
  const defaultsLink = useNavigation().linkTo(integrationHref(integration.id));

  return (
    <Popover.Menu
      gap={1}
      footer={
        <LineItemButton
          font="main-ui-action"
          title={t("actions.defaults.label")}
          icon={SvgSettings}
          href={defaultsLink.href}
          onClick={(event) => {
            onNavigate();
            defaultsLink.onClick(event);
          }}
          padding={0}
          rounding={2}
        />
      }
    >
      {[
        <Section
          key="header"
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          height="auto"
          gap={0.5}
        >
          <Button
            icon={SvgChevronLeft}
            prominence="internal"
            size="sm"
            aria-label={t("actions.back.label")}
            ref={backRef}
            onClick={onBack}
          />
          <Text font="main-ui-action" color="text-04" maxLines={1}>
            {integration.name}
          </Text>
        </Section>,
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
              {t("actions.loadError")}
            </Text>
            <Button size="sm" prominence="secondary" onClick={retry}>
              {t("retry.label")}
            </Button>
          </Section>
        ),
        ...rows.map((row) => (
          <ActionRow
            key={row.key}
            row={row}
            // Until the chat's options load, a pick would be dropped.
            disabled={
              !toolConfiguration.ready || !toolConfiguration.optionsLoaded
            }
            onPick={(policy) => pick(row.key, policy)}
            onReset={() => reset(row.key)}
          />
        )),
        !isLoading && !error && rows.length === 0 && (
          <Section key="empty" alignItems="start" height="auto" padding={2}>
            <Text font="secondary-body" color="text-03">
              {t("actions.empty")}
            </Text>
          </Section>
        ),
      ]}
    </Popover.Menu>
  );
}

interface ActionRowProps {
  row: ChatActionRow;
  onPick: (policy: ChatActionRow["value"]) => void;
  onReset: () => void;
  disabled: boolean;
}

function ActionRow({ row, onPick, onReset, disabled }: ActionRowProps) {
  const t = useTranslations("plugins.chat.popover");
  return (
    <Section
      flexDirection="row"
      justifyContent="between"
      alignItems="center"
      height="auto"
      gap={1}
      padding={1}
    >
      <Section alignItems="start" height="auto" grow={1} basis={0}>
        <Text
          font="main-ui-body"
          color="text-04"
          maxLines={1}
          // The tooltip replaces the overflow one, so it also names the
          // action in full.
          {...(row.description && row.description !== row.displayName
            ? {
                tooltip: markdown(
                  `**${escapeMarkdown(row.displayName)}**`,
                  "",
                  escapeMarkdown(row.description)
                ),
              }
            : { overflowTooltip: true })}
        >
          {row.displayName}
        </Text>
        {row.changed && (
          <Text font="secondary-body" color="text-03" maxLines={1}>
            {t("actions.changed")}
          </Text>
        )}
        {row.approvedForChat && (
          <Text font="secondary-body" color="text-03" maxLines={1}>
            {t("actions.approvedForChat")}
          </Text>
        )}
      </Section>
      {row.changed && (
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgRevert}
          tooltip={t("actions.reset.label")}
          aria-label={t("actions.reset.ariaLabel", { name: row.displayName })}
          disabled={disabled}
          onClick={onReset}
        />
      )}
      <PolicyToggle
        label={t("actions.choice", { name: row.displayName })}
        value={row.value}
        disabled={disabled}
        disabledValues={row.disabledValues}
        onChange={onPick}
      />
    </Section>
  );
}
