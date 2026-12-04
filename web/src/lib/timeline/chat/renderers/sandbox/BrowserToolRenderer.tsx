import { type ComponentProps, useEffect, useMemo } from "react";
import { CodePanel } from "@opal/components";
import { useTranslations } from "next-intl";
import { isJsonObject, type JsonValue } from "@/lib/json";
import {
  SvgBrowserFile,
  SvgCode,
  SvgEarth,
  SvgEye,
  SvgHourglass,
  SvgImage,
  SvgKeyboard,
  SvgMessageCircle,
  SvgMousePointer,
} from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { escapeMarkdown, markdown } from "@opal/utils";
import {
  type CustomToolPacket,
  type Packet,
  PacketType,
  readCustomToolCall,
} from "@/app/app/services/streamingModels";
import { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  SandboxCallContent,
  SandboxCallError,
} from "@/lib/timeline/chat/renderers/sandbox/sandboxCall";

/** The sandbox's browser tools (backend `browser_tools.py:BROWSER_TOOLS`). */
const BROWSER_TOOL_NAMES: ReadonlySet<string> = new Set([
  "browser_status",
  "browser_open",
  "browser_navigate",
  "browser_snapshot",
  "browser_act",
  "browser_wait_for",
  "browser_evaluate",
  "browser_dialog",
]);

export function isBrowserToolPacket(packet: Packet): boolean {
  return (
    packet.obj.type === PacketType.CUSTOM_TOOL_START &&
    BROWSER_TOOL_NAMES.has(packet.obj.tool_name)
  );
}

type Phase = "running" | "failed" | "canceled" | "done";

const MAX_PAGE_CHARS = 48;
const MAX_TYPED_CHARS = 40;

function clip(text: string, maxChars: number): string {
  return text.length > maxChars ? `${text.slice(0, maxChars)}…` : text;
}

function parseUrl(url: string): URL | null {
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

/** A page as a title names it: the host and the path, without the scheme,
 *  the query or a closing slash. Anything else shows as the model gave it. */
function pageName(url: string): string {
  // The tools also take a bare host, which they open over https.
  const parsed = /^https?:\/\//i.test(url)
    ? parseUrl(url)
    : parseUrl(`https://${url}`);
  // Without "www.", which a markdown title would turn into a link.
  const name = parsed?.host
    ? parsed.host.replace(/^www\./, "") + parsed.pathname.replace(/\/$/, "")
    : url;
  return clip(name, MAX_PAGE_CHARS);
}

function argString(
  args: Record<string, unknown> | null,
  name: string
): string | null {
  const value = args?.[name];
  return typeof value === "string" && value !== "" ? value : null;
}

/** A `browser_act` call says which action it took, with its text or key. */
function actStatus(
  t: ReturnType<
    typeof useTranslations<"chat.messages.timeline.sandbox.browser">
  >,
  phase: Phase,
  args: Record<string, unknown> | null
): string | RichStr {
  const text = argString(args, "text")?.trim();
  const key = argString(args, "key");
  switch (argString(args, "action")) {
    case "click":
      return t("act.click.status", { phase });
    case "type":
      // Typed text stays plain: its quotes already set it apart, and as
      // markdown an email or a URL in it would turn into a link.
      return text
        ? t("act.type.status", { phase, text: clip(text, MAX_TYPED_CHARS) })
        : t("act.status", { phase });
    case "hover":
      return t("act.hover.status", { phase });
    case "select":
      return t("act.select.status", { phase });
    case "drag":
      return t("act.drag.status", { phase });
    case "press":
      return key
        ? markdown(t("act.press.status", { phase, key: escapeMarkdown(key) }))
        : t("act.status", { phase });
    case "scroll":
      return t("act.scroll.status", { phase });
    case "upload":
      return t("act.upload.status", { phase });
    default:
      return t("act.status", { phase });
  }
}

/** Pointer actions get a cursor, typing a keyboard, uploads a browser with a file. */
function actIcon(args: Record<string, unknown> | null): IconFunctionComponent {
  switch (argString(args, "action")) {
    case "click":
    case "hover":
    case "select":
    case "drag":
    case "press":
    case "scroll":
      return SvgMousePointer;
    case "type":
      return SvgKeyboard;
    case "upload":
      return SvgBrowserFile;
    default:
      return SvgEarth;
  }
}

/** A value as plain lines: no quotes, braces or brackets. A list is one item
 *  per line, and an object one `name: value` per line, nested by indent. */
function plainLines(value: JsonValue, indent = ""): string[] {
  if (value === null || typeof value !== "object") {
    return String(value)
      .split("\n")
      .map((line) => indent + line);
  }
  if (Array.isArray(value)) {
    // A blank line parts items that are objects or lists.
    return value.flatMap((item, index) => {
      const lines = plainLines(item, indent);
      const parted = index > 0 && item !== null && typeof item === "object";
      return parted ? ["", ...lines] : lines;
    });
  }
  return Object.entries(value).flatMap(([key, item]) =>
    item !== null && typeof item === "object"
      ? [`${indent}${key}:`, ...plainLines(item, `${indent}  `)]
      : [`${indent}${key}: ${String(item)}`]
  );
}

/** What a page script returned, as plain text, or null for no result. The
 *  result is one line of JSON with the value beside the tab, which the
 *  Browser panel shows. Empty text is a result with nothing in it. */
function scriptOutput(data: JsonValue | undefined): string | null {
  if (data === undefined || data === null) return null;
  let parsed: JsonValue = data;
  if (typeof data === "string") {
    try {
      parsed = JSON.parse(data);
    } catch {
      return data;
    }
  }
  if (!isJsonObject(parsed)) return plainLines(parsed).join("\n");
  const { tab: _tab, ...result } = parsed;
  const keys = Object.keys(result);
  if (keys.length === 0) return null;
  const returned =
    keys.length === 1 && result.value !== undefined ? result.value : result;
  return plainLines(returned).join("\n");
}

/** The earth stands for the browser itself: its tabs and where they go. */
function stepIcon(
  toolName: string,
  args: Record<string, unknown> | null
): IconFunctionComponent {
  switch (toolName) {
    case "browser_act":
      return actIcon(args);
    case "browser_snapshot":
      return argString(args, "screenshot_path") ? SvgImage : SvgEye;
    case "browser_evaluate":
      return SvgCode;
    case "browser_wait_for":
      return SvgHourglass;
    case "browser_dialog":
      return SvgMessageCircle;
    default:
      return SvgEarth;
  }
}

type BrowserToolRendererProps = ComponentProps<
  MessageRenderer<CustomToolPacket, {}>
>;

/** One browser tool call: a title that says what it did to the page. */
export function BrowserToolRenderer({
  packets,
  onComplete,
  renderType,
  stopPacketSeen,
  children,
}: BrowserToolRendererProps) {
  const t = useTranslations("chat.messages.timeline.sandbox.browser");
  const { toolName, call, error, data } = useMemo(() => {
    let toolName = "";
    let error: string | null = null;
    let data: JsonValue | undefined = undefined;
    for (const { obj } of packets) {
      if (obj.type === PacketType.CUSTOM_TOOL_START) {
        toolName = obj.tool_name;
      } else if (obj.type === PacketType.CUSTOM_TOOL_DELTA) {
        data = obj.data;
        if (obj.error) error = obj.error.message;
      }
    }
    return {
      toolName,
      call: readCustomToolCall(packets),
      error,
      data,
    };
  }, [packets]);

  useEffect(() => {
    if (call.isComplete) onComplete();
  }, [call.isComplete, onComplete]);

  const phase: Phase = call.isComplete
    ? call.failed
      ? "failed"
      : "done"
    : stopPacketSeen
      ? "canceled"
      : "running";
  const url = typeof call.args?.url === "string" ? call.args.url : null;
  const history =
    typeof call.args?.history === "string" ? call.args.history : null;

  let status: string | RichStr;
  switch (toolName) {
    case "browser_open":
      status = url
        ? markdown(
            t("open.status", { phase, target: escapeMarkdown(pageName(url)) })
          )
        : t("openBlank.status", { phase });
      break;
    case "browser_navigate":
      status = url
        ? markdown(
            t("navigate.status", {
              phase,
              target: escapeMarkdown(pageName(url)),
            })
          )
        : t("history.status", { phase, history: history ?? "reload" });
      break;
    case "browser_snapshot":
      status = t("snapshot.status", { phase });
      break;
    case "browser_act":
      status = actStatus(t, phase, call.args);
      break;
    case "browser_wait_for":
      status = t("waitFor.status", { phase });
      break;
    case "browser_evaluate":
      // The model's own line for what the script does. A call that failed or
      // was canceled says so.
      status =
        ((phase === "running" || phase === "done") &&
          argString(call.args, "description")?.trim()) ||
        t("evaluate.status", { phase });
      break;
    case "browser_dialog":
      status = t("dialog.status", { phase });
      break;
    default:
      status = t("check.status", { phase });
  }

  // The title says what a call did, and the Browser panel shows the page.
  // Beyond an error, only a script has more to show: what it returned.
  const output =
    toolName === "browser_evaluate" && !error ? scriptOutput(data) : null;
  const content =
    output !== null || error ? (
      <SandboxCallContent renderType={renderType}>
        {output !== null && (
          <CodePanel>
            <CodePanel.Output>
              {output || t("evaluate.emptyResult")}
            </CodePanel.Output>
          </CodePanel>
        )}
        {error && <SandboxCallError error={error} />}
      </SandboxCallContent>
    ) : null;

  return children([
    {
      icon: stepIcon(toolName, call.args),
      status,
      supportsCollapsible: content !== null,
      content,
    },
  ]);
}
