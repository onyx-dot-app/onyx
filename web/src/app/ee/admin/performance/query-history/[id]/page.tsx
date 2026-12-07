"use client";
import { use } from "react";
import { useTranslations } from "next-intl";

import { Divider, Text } from "@opal/components";
import Title from "@/components/ui/title";
import { Spacer } from "@opal/components";
import {
  ChatSessionSnapshot,
  MessageSnapshot,
} from "@/app/ee/admin/performance/usage/types";
import { SvgBook } from "@opal/icons";
import { timestampToReadableDate } from "@/lib/dateUtils";
import BackButton from "@/refresh-components/buttons/BackButton";
import { FeedbackBadge } from "@/app/ee/admin/performance/query-history/FeedbackBadge";
import { errorHandlingFetcher } from "@/lib/fetcher";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { ErrorCallout } from "@/components/ErrorCallout";
import { PageLoader } from "@opal/loaders";
import CardSection from "@/components/admin/CardSection";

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

export default function QueryPage(props: { params: Promise<{ id: string }> }) {
  const t = useTranslations("admin.queryHistory");
  const params = use(props.params);
  const {
    data: chatSessionSnapshot,
    isLoading,
    error,
  } = useSWR<ChatSessionSnapshot>(
    SWR_KEYS.adminChatSession(params.id),
    errorHandlingFetcher
  );

  if (isLoading) {
    return <PageLoader />;
  }

  if (!chatSessionSnapshot || error) {
    return (
      <ErrorCallout
        errorTitle={t("detail.errorTitle.title")}
        errorMsg={t("detail.fetchFailed.message", { error: String(error) })}
      />
    );
  }

  return (
    <main className="pt-4 mx-auto container">
      <BackButton fallback="/ee/admin/performance/query-history" />

      <CardSection className="mt-4">
        <Title>{t("detail.header.title")}</Title>

        <Spacer rem={0.25} />
        {chatSessionSnapshot.assistant_name && (
          <Text as="p">{chatSessionSnapshot.assistant_name}</Text>
        )}
        <Spacer rem={0.25} />
        <Text as="p">
          {`${
            chatSessionSnapshot.user_email
              ? `${chatSessionSnapshot.user_email}, `
              : ""
          }${timestampToReadableDate(chatSessionSnapshot.time_created)}, ${
            chatSessionSnapshot.flow_type
          }`}
        </Text>

        <Divider />

        <div className="flex flex-col">
          {chatSessionSnapshot.messages.map((message) => {
            return <MessageDisplay key={message.id} message={message} />;
          })}
        </div>
      </CardSection>
    </main>
  );
}
