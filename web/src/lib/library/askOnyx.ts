import type { AppLinkProps, AppPosition } from "@/lib/navigation/hooks";
import type { LibraryFileView } from "@/lib/library/types";

export type AskOnyxFile = Pick<
  LibraryFileView,
  "id" | "origin_chat_id" | "origin_chat_owned"
>;

/**
 * Where Ask Onyx goes for a Library file: back to the chat that made it, with
 * the file open in its panel, when that chat is the user's and exists; else
 * a new chat with the file attached and open, and an empty prompt.
 */
export function askOnyxLink(
  appPosition: AppPosition,
  file: AskOnyxFile
): AppLinkProps {
  if (file.origin_chat_id && file.origin_chat_owned)
    return appPosition.linkToChat(file.origin_chat_id, file.id);
  return appPosition.linkToNewSession(undefined, file.id);
}
