"use client";

import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import PayloadView from "@/sections/approvals/PayloadView";

export interface PageRequestListItem {
  /** The name that the page asks for the request by. */
  name: string;
  /** The integration's name. Null: the action is gone. */
  app: string | null;
  /** The action's display name. */
  action: string | null;
  /** The arguments that each run of the request sends. */
  arguments: Record<string, unknown>;
  /** Why the request does not run, when the list says so. */
  note?: string;
}

interface PageRequestListProps {
  label: string;
  requests: readonly PageRequestListItem[];
}

/** The data requests of a hosted page as a person approves them: each with
 * its name, its app and action, and its fixed arguments. The model and the
 * integrations choose these strings, so they show without bidi controls. */
export default function PageRequestList({
  label,
  requests,
}: PageRequestListProps) {
  const tCard = useTranslations("common.approvalCard");
  return (
    <Section
      role="list"
      aria-label={label}
      gap={0.75}
      alignItems="stretch"
      height="auto"
    >
      {requests.map((request) => (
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
            description={
              request.app !== null && request.action !== null
                ? tCard("headline.singleAction", {
                    action: stripBidiControls(request.action),
                    app: stripBidiControls(request.app),
                  })
                : undefined
            }
          />
          {Object.keys(request.arguments).length > 0 && (
            <PayloadView payload={request.arguments} showNull />
          )}
          {request.note !== undefined && (
            <Text as="p" font="secondary-body" color="status-warning-05">
              {request.note}
            </Text>
          )}
        </Section>
      ))}
    </Section>
  );
}
