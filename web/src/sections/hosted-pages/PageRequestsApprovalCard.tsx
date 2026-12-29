"use client";

import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type { ApprovalSubmitDecision } from "@/lib/approvals/types";
import type { PageRequestsApproval } from "@/lib/hostedPages/approval";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import PayloadView from "@/sections/approvals/PayloadView";

interface PageRequestsApprovalCardProps {
  /** The page and the whole list of data requests that it gets. */
  approval: PageRequestsApproval;
  /** The tool that made the request, which names the card's action. */
  toolName: string;
  /** A plugin hook's reason for asking. */
  reason?: string | null;
  /** Who asks: a background subagent's name. Defaults to Onyx. */
  requester?: string;
  expiresAt?: string | null;
  onDecide: (decision: ApprovalSubmitDecision) => Promise<void>;
}

/** The approval card of a publish of a hosted page's data requests: each
 * request with its app, its action and its fixed arguments. The approval is
 * for this list only, so the card offers none for the rest of the chat. */
export default function PageRequestsApprovalCard({
  approval,
  toolName,
  reason,
  requester,
  expiresAt,
  onDecide,
}: PageRequestsApprovalCardProps) {
  const t = useTranslations("chat.hostedPage.requestsApproval");
  const tCard = useTranslations("common.approvalCard");
  return (
    <ApprovalCard
      actions={[{ id: toolName, name: t("headline") }]}
      title={t("title", {
        requester:
          requester === undefined
            ? tCard("defaultRequester")
            : stripBidiControls(requester),
        // The model chooses the page's title.
        page: stripBidiControls(approval.page),
      })}
      subtitle={
        approval.requests.length === 0 ? t("removeAll") : t("description")
      }
      approveLabel={{
        button: t("approve.button"),
        ariaLabel: t("approve.ariaLabel"),
      }}
      canApproveForSession={false}
      expiresAt={expiresAt}
      onDecide={onDecide}
      body={
        <Section gap={0.75} alignItems="stretch" height="auto">
          {reason && (
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {stripBidiControls(reason)}
            </Text>
          )}
          {approval.requests.length > 0 && (
            <Section
              role="list"
              aria-label={t("list.label")}
              gap={0.75}
              alignItems="stretch"
              height="auto"
            >
              {approval.requests.map((request) => (
                <Section
                  key={request.name}
                  role="listitem"
                  gap={0.25}
                  alignItems="stretch"
                  height="auto"
                >
                  <Content
                    font="secondary-mono"
                    title={stripBidiControls(request.name)}
                    description={tCard("headline.singleAction", {
                      action: stripBidiControls(request.action),
                      app: stripBidiControls(request.app),
                    })}
                  />
                  {Object.keys(request.arguments).length > 0 && (
                    <PayloadView payload={request.arguments} showNull />
                  )}
                </Section>
              ))}
            </Section>
          )}
        </Section>
      }
    />
  );
}
