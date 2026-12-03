import { OnyxDocument } from "@/lib/search/types";
import { getSourceDisplayName } from "@/lib/connectors/utils";
import { SubQuestionDetail } from "@/app/app/types";
import { ValidSources } from "@/lib/connectors/types/source";
import { SourceInfo } from "./SourceTagDetailsCard";

const MAX_TITLE_LENGTH = 40;

function truncateText(str: string, maxLength: number): string {
  if (str.length <= maxLength) return str;
  return str.slice(0, maxLength) + "...";
}

/**
 * Convert an OnyxDocument to a SourceInfo object for use with SourceTag
 */
export function documentToSourceInfo(doc: OnyxDocument): SourceInfo {
  const sourceType = doc.source_type;

  return {
    id: doc.document_id,
    title: doc.semantic_identifier || "Unknown",
    sourceType,
    sourceUrl: doc.link,
    description: doc.blurb,
    metadata: doc.updated_at
      ? {
          date: doc.updated_at,
        }
      : undefined,
  };
}

/**
 * Convert a SubQuestionDetail to a SourceInfo object for use with SourceTag
 */
export function questionToSourceInfo(
  question: SubQuestionDetail,
  index: number
): SourceInfo {
  return {
    id: `question-${question.level}-${question.level_question_num}`,
    title: truncateText(question.question, MAX_TITLE_LENGTH),
    sourceType: ValidSources.NotApplicable,
    description: question.answer,
    isQuestion: true,
    questionData: question,
  };
}

/**
 * Get a display name for a source, used for inline citations
 */
export function getDisplayNameForSource(doc: OnyxDocument): string {
  const sourceType = doc.source_type;

  if (sourceType === ValidSources.Web || doc.is_internet) {
    return truncateText(doc.semantic_identifier || "", MAX_TITLE_LENGTH);
  }

  return (
    getSourceDisplayName(sourceType) ||
    truncateText(doc.semantic_identifier || "", MAX_TITLE_LENGTH)
  );
}
