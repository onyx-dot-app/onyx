import { parseVmLink, vmFileUrl } from "@/lib/chat/artifactLink";
import { isBareFileName } from "@/lib/filePreview/format";
import { isBareRelativeHref } from "@/lib/utils";

/** Whether `target` is a relative path or a file name, with any query or
 * fragment. */
export function isRelativeFileHref(target: string): boolean {
  const path = target.split(/[?#]/, 1)[0] ?? "";
  return isBareRelativeHref(target) || isBareFileName(path);
}

/**
 * The URL of the VM file that a link or image of an answer in the chat
 * `chatSessionId` names, such as `chart.png` or `out/report.pdf`, or null
 * when `href` names no VM file.
 */
export function answerVmFileUrl(
  href: string,
  chatSessionId: string | null
): string | null {
  const target = href.trim();
  if (!target) return null;
  const link = parseVmLink(target, chatSessionId, isRelativeFileHref(target));
  return link ? vmFileUrl(link) : null;
}
