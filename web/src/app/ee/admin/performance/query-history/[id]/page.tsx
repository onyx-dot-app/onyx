"use client";
import { use } from "react";
import { useTranslations } from "next-intl";

import { Divider, Text } from "@opal/components";
import { SettingsLayouts } from "@opal/layouts";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  ChatSessionSnapshot,
  MessageSnapshot,
} from "@/app/ee/admin/usage-and-analytics/types";
import { SvgBook } from "@opal/icons";
import { timestampToReadableDate } from "@/lib/dateUtils";
import { FeedbackBadge } from "../FeedbackBadge";
import { errorHandlingFetcher } from "@/lib/fetcher";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";

function MessageDisplay({ message }: { message: MessageSnapshot }) {
  const t = useTranslations("admin.queryHistory");
  return (
    <div>
      <p className="text-xs font-bold mb-1">
        {message.message_type === "user"
          ? t("detail.user.label")
          : t("detail.ai.label")}
      </p>
      <Text as="p">{message.message}</Text>
      {message.documents.length > 0 && (
        <div className="flex flex-col gap-y-2 mt-2">
          <p className="font-bold text-xs">
            {t("detail.referenceDocuments.title")}
          </p>
          {message.documents.slice(0, 5).map((document) => {
            return (
              <div className="text-sm flex" key={document.document_id}>
                <SvgBook
                  size={14}
                  className={
                    "my-auto me-1" + (document.link ? " text-link" : " ")
                  }
                />
                {document.link ? (
                  <a
                    href={document.link}
                    target="_blank"
                    className="text-link"
                    rel="noreferrer"
                  >
                    {document.semantic_identifier}
                  </a>
                ) : (
                  document.semantic_identifier
                )}
              </div>
            );
          })}
        </div>
      )}
      {message.feedback_type && (
        <div className="mt-2">
          <p className="font-bold text-xs">{t("detail.feedback.title")}</p>
          {message.feedback_text && <Text as="p">{message.feedback_text}</Text>}
          <div className="mt-1">
            <FeedbackBadge feedback={message.feedback_type} />
          </div>
        </div>
      )}
      <Divider />
    </div>
  );
}

const route = ADMIN_ROUTES.QUERY_HISTORY;

export default function QueryPage(props: { params: Promise<{ id: string }> }) {
  const t = useTranslations("admin.queryHistory");
  const adminRouteTitle = useAdminRouteTitle();
  const params = use(props.params);
  const {
    data: chatSessionSnapshot,
    isLoading,
    error,
  } = useSWR<ChatSessionSnapshot>(
    SWR_KEYS.adminChatSession(params.id),
    errorHandlingFetcher
  );
  const failed = !isLoading && (!chatSessionSnapshot || Boolean(error));

  return (
    <SettingsLayouts.Root
      loading={isLoading}
      error={
        failed
          ? t("detail.fetchFailed.message", { error: String(error) })
          : false
      }
    >
      <SettingsLayouts.Header
        trail={[{ label: adminRouteTitle(route), href: route.path }]}
        title={t("detail.header.title")}
        description={
          chatSessionSnapshot
            ? [
                chatSessionSnapshot.assistant_name,
                chatSessionSnapshot.user_email,
                timestampToReadableDate(chatSessionSnapshot.time_created),
                chatSessionSnapshot.flow_type,
              ]
                .filter(Boolean)
                .join(", ")
            : undefined
        }
        divider
      />
      <SettingsLayouts.Body gap={0}>
        {chatSessionSnapshot?.messages.map((message) => (
          <MessageDisplay key={message.id} message={message} />
        ))}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
