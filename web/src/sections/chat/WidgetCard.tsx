"use client";

import {
  createContext,
  memo,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, CodePanel, Text } from "@opal/components";
import { SvgAlertCircle, SvgCode, SvgDownload, SvgEye } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import { CodeBlockBody } from "@/lib/timeline/components/bodies/CodeBlockBody";
import { downloadFile } from "@/lib/download";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { readThemeTokens } from "@/lib/appearance/themeTokens";
import {
  buildWidgetDocument,
  buildWidgetSvgDownload,
  widgetMode,
} from "@/lib/widgets/document";
import { parseWidgetMessage, WIDGET_MIN_HEIGHT } from "@/lib/widgets/messages";
import {
  readWidgetFontFaces,
  widgetThemeVariables,
  type WidgetThemeMode,
} from "@/lib/widgets/theme";
import type { WidgetState } from "@/lib/timeline/chat/hooks/packetProcessor";

/** A visual mounts once its card is this close to the view. */
const MOUNT_MARGIN = "800px 0px";
/** A mounted visual that has not said `ready` by then did not load. */
export const WIDGET_READY_TIMEOUT_MS = 5000;
/** A visual can ask to send a message at most once in this time. */
export const WIDGET_PROMPT_INTERVAL_MS = 1000;
/** Send waits this long after the message's text changes. */
export const WIDGET_SEND_DELAY_MS = 1000;

/**
 * How a visual's message reaches the chat: the composer's send path, and its
 * queue while a response runs. The chat page provides it; a view without a
 * composer, such as a shared chat, does not, and visuals there send nothing.
 */
export interface WidgetPromptTarget {
  /** A response runs: a sent message waits in the chat's queue. */
  responding: boolean;
  /** The chat's queue takes a message now. */
  canQueue: boolean;
  send: (text: string) => void;
  queue: (text: string) => void;
}

export const WidgetPromptContext = createContext<WidgetPromptTarget | null>(
  null
);

interface WidgetCardProps {
  /** The visual's snake_case ID and file name. */
  title: string;
  code: string;
  state: WidgetState;
}

interface PendingPrompt {
  id: number;
  text: string;
  /** It replaced an earlier text. */
  changed: boolean;
}

/**
 * A visual that the model drew, in the answer. While its code streams, a
 * loader with the amount written and a toggle to the code. Once complete,
 * the visual in a sandboxed frame, mounted near the view and kept mounted. A
 * message from the visual waits in a row below it for the user's Send.
 */
export const WidgetCard = memo(function WidgetCard({
  title,
  code,
  state,
}: WidgetCardProps) {
  const t = useTranslations("chat.messages.widget");
  const formatBytes = useFormatBytes();
  const mode: WidgetThemeMode =
    useTheme().resolvedTheme === "dark" ? "dark" : "light";
  const promptTarget = useContext(WidgetPromptContext);
  const [element, setElement] = useState<HTMLDivElement | null>(null);
  const [frame, setFrame] = useState<HTMLIFrameElement | null>(null);
  // Built once, when the visual mounts: a new document would reload it.
  const [srcDoc, setSrcDoc] = useState<string | null>(null);
  // The theme mode the frame last got, in its document or a message.
  const frameMode = useRef<WidgetThemeMode | null>(null);
  const loads = useRef(0);
  const lastPromptAt = useRef(-Infinity);
  const promptCount = useRef(0);
  const [ready, setReady] = useState(false);
  const [failure, setFailure] = useState<"timeout" | "navigated" | null>(null);
  const [runtimeError, setRuntimeError] = useState<string | null>(null);
  const [height, setHeight] = useState(WIDGET_MIN_HEIGHT);
  const [showCode, setShowCode] = useState(false);
  const [prompt, setPrompt] = useState<PendingPrompt | null>(null);

  const complete = state === "complete";

  useEffect(() => {
    if (!element || !complete || srcDoc !== null) return;
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (!entry?.isIntersecting) return;
        observer.disconnect();
        frameMode.current = mode;
        setSrcDoc(
          buildWidgetDocument({
            code,
            theme: {
              mode,
              variables: widgetThemeVariables(readThemeTokens(), mode),
            },
            origin: window.location.origin,
            fontFaces: readWidgetFontFaces(),
          })
        );
      },
      { rootMargin: MOUNT_MARGIN }
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element, complete, srcDoc, code, mode]);

  useEffect(() => {
    if (srcDoc === null || ready || failure !== null) return;
    const timer = setTimeout(
      () => setFailure("timeout"),
      WIDGET_READY_TIMEOUT_MS
    );
    return () => clearTimeout(timer);
  }, [srcDoc, ready, failure]);

  // Listens from the commit that mounts the frame, so its first messages
  // cannot arrive before the listener.
  useLayoutEffect(() => {
    if (!frame) return;
    const onMessage = (event: MessageEvent) => {
      const message = parseWidgetMessage(event, frame.contentWindow);
      if (!message) return;
      switch (message.type) {
        case "ready":
          setReady(true);
          return;
        case "size":
          setHeight(message.height);
          return;
        case "error":
          setRuntimeError((current) => current ?? message.message);
          return;
        case "prompt": {
          // Only a frame that the user clicked or tabbed into has focus: a
          // visual cannot ask without the user acting in it.
          if (document.activeElement !== frame) return;
          const now = Date.now();
          if (now - lastPromptAt.current < WIDGET_PROMPT_INTERVAL_MS) return;
          lastPromptAt.current = now;
          if (prompt?.text === message.text) return;
          promptCount.current += 1;
          setPrompt({
            id: promptCount.current,
            text: message.text,
            changed: prompt !== null,
          });
          return;
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [frame, prompt]);

  // A theme change goes to the visual as a message, so it keeps its state.
  useEffect(() => {
    if (!frame || !ready || frameMode.current === mode) return;
    // The page's theme class changes in an effect after this one.
    const request = requestAnimationFrame(() => {
      frameMode.current = mode;
      frame.contentWindow?.postMessage(
        {
          type: "theme",
          mode,
          variables: widgetThemeVariables(readThemeTokens(), mode),
        },
        "*"
      );
    });
    return () => cancelAnimationFrame(request);
  }, [frame, ready, mode]);

  const svg = widgetMode(code) === "svg";
  const fileName = `${title || "visual"}.${svg ? "svg" : "html"}`;
  const toggleLabel = showCode ? t("showVisual") : t("showCode");
  const noticeText =
    state === "stopped"
      ? t("notice.stopped")
      : state === "failed"
        ? t("notice.failed")
        : failure === "timeout"
          ? t("notice.timeout")
          : failure === "navigated"
            ? t("notice.navigated")
            : runtimeError !== null
              ? t("notice.runtimeError")
              : null;
  // A visual that failed to load shows its code; a runtime error keeps it.
  const showsVisual = complete && failure === null;

  return (
    <div ref={setElement} data-testid="widget-card" data-state={state}>
      <Section gap={0.5} alignItems="stretch" height="auto">
        <CodeBlockBody
          code={code}
          language={svg ? "xml" : "html"}
          fileName={title || t("label")}
          streaming={state === "streaming"}
          codeShown={showCode}
          controls={
            (state === "streaming" || showsVisual) && (
              <>
                <Button
                  icon={showCode ? SvgEye : SvgCode}
                  size="2xs"
                  prominence="tertiary"
                  tooltip={toggleLabel}
                  aria-label={toggleLabel}
                  onClick={() => setShowCode(!showCode)}
                />
                {showsVisual && (
                  <Button
                    icon={SvgDownload}
                    size="2xs"
                    prominence="tertiary"
                    tooltip={t("download", { fileName })}
                    aria-label={t("download", { fileName })}
                    onClick={() => {
                      const variables = widgetThemeVariables(
                        readThemeTokens(),
                        mode
                      );
                      downloadFile(fileName, {
                        content: svg
                          ? buildWidgetSvgDownload(code, variables)
                          : buildWidgetDocument({
                              code,
                              theme: { mode, variables },
                              origin: window.location.origin,
                              download: true,
                            }),
                        mimeType: svg ? "image/svg+xml" : "text/html",
                      });
                    }}
                  />
                )}
              </>
            )
          }
          notice={
            noticeText !== null && (
              <CodePanel.Content>
                <div role="status">
                  <Content
                    icon={SvgAlertCircle}
                    title={noticeText}
                    description={
                      showsVisual && runtimeError ? runtimeError : undefined
                    }
                    font="secondary-action"
                  />
                </div>
              </CodePanel.Content>
            )
          }
          view={
            state === "streaming" ? (
              <div
                className="answer-widget answer-widget-pending"
                hidden={showCode}
              >
                <TextLoader font="secondary-body">
                  {t("drawing", { size: formatBytes(code.length) })}
                </TextLoader>
              </div>
            ) : showsVisual ? (
              <div className="answer-widget" hidden={showCode}>
                {srcDoc !== null ? (
                  <iframe
                    ref={setFrame}
                    title={title || t("label")}
                    srcDoc={srcDoc}
                    // Scripts only: an opaque origin, with no forms, popups,
                    // dialogs or navigation of the chat page.
                    sandbox="allow-scripts"
                    allow=""
                    referrerPolicy="no-referrer"
                    className="answer-widget-frame"
                    style={{ height }}
                    onLoad={() => {
                      // The first load is the document; another is the
                      // frame navigating itself away.
                      loads.current += 1;
                      if (loads.current > 1) setFailure("navigated");
                    }}
                  />
                ) : (
                  <div style={{ height: WIDGET_MIN_HEIGHT }} aria-hidden />
                )}
              </div>
            ) : undefined
          }
        />
        {prompt && promptTarget && showsVisual && (
          <WidgetPromptRow
            key={prompt.id}
            text={prompt.text}
            changed={prompt.changed}
            target={promptTarget}
            onClose={() => setPrompt(null)}
          />
        )}
      </Section>
    </div>
  );
});

interface WidgetPromptRowProps {
  text: string;
  changed: boolean;
  target: WidgetPromptTarget;
  onClose: () => void;
}

/**
 * The message a visual asks to send, in full, with Send and Cancel. Only a
 * click on Send sends it. Send waits `WIDGET_SEND_DELAY_MS` after the text
 * shows, so a visual cannot swap the text under a click.
 */
function WidgetPromptRow({
  text,
  changed,
  target,
  onClose,
}: WidgetPromptRowProps) {
  const t = useTranslations("chat.messages.widget.prompt");
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setArmed(true), WIDGET_SEND_DELAY_MS);
    return () => clearTimeout(timer);
  }, []);
  const blocked = target.responding && !target.canQueue;

  return (
    <div
      role="group"
      aria-label={t("label")}
      data-testid="widget-prompt"
      className="answer-widget-prompt"
    >
      <Section gap={0.5} alignItems="stretch" height="auto">
        <Text as="p" font="secondary-action" color="text-04">
          {changed ? t("changed") : t("title")}
        </Text>
        <div
          className="answer-widget-prompt-text"
          data-testid="widget-prompt-text"
        >
          {text}
        </div>
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          gap={1}
          height="auto"
        >
          <Section gap={0} alignItems="start" height="auto">
            <Text font="secondary-body" color="text-03">
              {t("characters", { count: text.length })}
            </Text>
            {target.responding && (
              <Text font="secondary-body" color="text-03">
                {blocked ? t("queueUnavailable") : t("queued")}
              </Text>
            )}
          </Section>
          <Section flexDirection="row" width="fit" gap={0.5} height="auto">
            <Button size="md" prominence="secondary" onClick={onClose}>
              {t("cancel")}
            </Button>
            <Button
              size="md"
              disabled={!armed || blocked}
              onClick={() => {
                if (target.responding) target.queue(text);
                else target.send(text);
                onClose();
              }}
            >
              {t("send")}
            </Button>
          </Section>
        </Section>
      </Section>
    </div>
  );
}
