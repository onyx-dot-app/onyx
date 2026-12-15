import { createContext } from "react";

/**
 * The chat shows to a viewer who does not own it: a shared chat. The message
 * list and its controls read it to hide what only the owner does: feedback,
 * regenerate, retry, edit, version switch, the pick of a multi-model response
 * and the decision of an approval request or a question.
 */
export const SharedChatContext = createContext(false);
