import { apiFetch } from "@/api/client";
import type { ChatStream } from "@/chat/interfaces";
import type { ToolQuestionAnswer } from "@/chat/streamingModels";

export type QuestionAnswersBody =
  { answers: ToolQuestionAnswer[] } | { message: string } | { decline: true };

export interface QuestionAnswersResponse {
  question_request_id: string;
  // The request's own for answers from its card, or every question that a typed message answered.
  answered_question_request_ids: string[];
  continuation: ChatStream | null;
}

export function postQuestionAnswers(
  questionRequestId: string,
  body: QuestionAnswersBody,
): Promise<QuestionAnswersResponse> {
  return apiFetch<QuestionAnswersResponse>(
    `/chat/question-requests/${encodeURIComponent(questionRequestId)}/answers`,
    { method: "POST", body },
  );
}
