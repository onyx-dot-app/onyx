"use client";

import {
  createContext,
  memo,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslations } from "next-intl";
import { useTheme } from "next-themes";
import { Button, Text } from "@opal/components";
import { SvgAlertCircle } from "@opal/icons";
import { BlockLoader } from "@opal/loaders";
import { prefersReducedMotion, subscribeReducedMotion } from "@opal/utils";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";
import { readThemeTokens } from "@/lib/appearance/themeTokens";
import {
  buildWidgetDocument,
  compatibleWidgetCode,
  partialWidgetMarkup,
  widgetContentPolicy,
  WIDGET_PROMPT_INTERVAL_MS,
  WIDGET_MIN_HEIGHT,
  widgetThemeVariables,
  type WidgetThemeMode,
} from "@onyx-ai/shared/widgets";
import { parseWidgetMessage } from "@/lib/widgets/messages";
import { readWidgetFontFaces } from "@/lib/widgets/theme";
import type { WidgetState } from "@/lib/timeline/chat/hooks/packetProcessor";

/** Outside the chat, a visual mounts once its card is this close to the view. */
const MOUNT_MARGIN = "800px 0px";
/** A mounted visual that has not said `ready` by then did not load. */
export const WIDGET_READY_TIMEOUT_MS = 5000;
/** A visual whose bridge has not said `alive` for this long is gone. */
export const WIDGET_ALIVE_TIMEOUT_MS = 5000;

/**
 * Sends a visual's message as the user's next message; resolves to false
 * when the chat did not take it. The chat page provides it. A view without
 * a composer, such as a shared chat, does not, and visuals there send
 * nothing.
 */
export const WidgetSendContext = createContext<
  ((text: string) => Promise<boolean>) | null
>(null);

interface WidgetCardProps {
  /** The visual's snake_case ID. */
  title: string;
  code: string;
  state: WidgetState;
}

interface WidgetMount {
  srcDoc: string;
  secret: string;
  /** The document takes its content from `render` messages. */
  live: boolean;
}

/**
 * A visual that the model drew, in the answer, on the page's background.
 * A visual that streams when the card first renders mounts at once and draws
 * in as the model writes it; its scripts run once the code is complete.
 * Other visuals mount near the view with their code. The frame goes away
 * when its document does: a navigation, a bridge that stops answering, or
 * a document that does not load twice.
 */
export const WidgetCard = memo(function WidgetCard({
  title,
  code,
  state,
}: WidgetCardProps) {
  const t = useTranslations("chat.messages.widget");
  const mode: WidgetThemeMode =
    useTheme().resolvedTheme === "dark" ? "dark" : "light";
  const send = useContext(WidgetSendContext);
  const observeNearViewport = useOptionalScrollContainer()?.observeNearViewport;
  const [element, setElement] = useState<HTMLDivElement | null>(null);
  const [near, setNear] = useState(state === "streaming");
  const [frame, setFrame] = useState<HTMLIFrameElement | null>(null);
  const [mount, setMount] = useState<WidgetMount | null>(null);
  const [retried, setRetried] = useState(false);
  const [ready, setReady] = useState(false);
  const [lost, setLost] = useState(false);
  const [runtimeError, setRuntimeError] = useState(false);
  const [height, setHeight] = useState(WIDGET_MIN_HEIGHT);
  const [drawn, setDrawn] = useState(false);
  const [unsent, setUnsent] = useState<string | null>(null);
  const [link, setLink] = useState<string | null>(null);
  // The theme mode the frame last got, in its document or a message.
  // The OS's or the app's reduced motion, which the visual follows too.
  const reducedMotion = useSyncExternalStore(
    subscribeReducedMotion,
    prefersReducedMotion,
    () => false
  );
  // The theme the frame last got, in its document or a message.
  const frameTheme = useRef<string | null>(null);
  const lastAlive = useRef(0);
  const shownHeight = useRef(WIDGET_MIN_HEIGHT);
  const lastPromptAt = useRef(-Infinity);
  const lastLinkAt = useRef(-Infinity);
  // What the live document last got, and whether that was the final code.
  const rendered = useRef<{ markup: string; final: boolean } | null>(null);

  const hasCode = code.trim().length > 0;

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- IntersectionObserver that mounts the visual once its card nears the view
  useEffect(() => {
    if (!element || near) return;
    // In the chat, the transcript's own observer knows its scroll box.
    if (observeNearViewport)
      return observeNearViewport(element, (isNear) => {
        if (isNear) setNear(true);
      });
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting) setNear(true);
      },
      { rootMargin: MOUNT_MARGIN }
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [element, near, observeNearViewport]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- builds the frame document from the theme tokens and fonts that the page DOM holds after commit
  useEffect(() => {
    if (!near || mount !== null || lost || (!hasCode && state !== "streaming"))
      return;
    // Not `randomUUID`, which needs a secure context.
    const secret = Array.from(
      crypto.getRandomValues(new Uint8Array(16)),
      (byte) => byte.toString(16).padStart(2, "0")
    ).join("");
    frameTheme.current = `${mode} ${reducedMotion}`;
    rendered.current = null;
    setMount({
      secret,
      live: state !== "complete",
      srcDoc: buildWidgetDocument({
        code,
        live: state !== "complete",
        theme: {
          mode,
          variables: widgetThemeVariables(readThemeTokens(), mode),
          reducedMotion,
        },
        assetBase: window.location.origin,
        secret,
        fontFaces: readWidgetFontFaces(),
      }),
    });
  }, [near, mount, lost, hasCode, state, code, mode, reducedMotion]);

  // A document that did not load gets one more try, as a new document with
  // the code as it is then.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- ready timer for the frame document, which reads the latest retry state when it fires
  useEffect(() => {
    if (mount === null || ready || lost) return;
    const timer = setTimeout(() => {
      if (retried) {
        setLost(true);
        return;
      }
      setRetried(true);
      setMount(null);
    }, WIDGET_READY_TIMEOUT_MS);
    return () => clearTimeout(timer);
  }, [mount, ready, lost, retried]);

  // Listens from the commit that mounts the frame, so its first messages
  // cannot arrive before the listener.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- window message listener for the frame, added in the commit that mounts the frame
  useLayoutEffect(() => {
    if (!frame || !mount) return;
    const onMessage = (event: MessageEvent) => {
      const message = parseWidgetMessage(
        event,
        frame.contentWindow,
        mount.secret
      );
      if (!message) return;
      switch (message.type) {
        case "ready":
          lastAlive.current = Date.now();
          setReady(true);
          return;
        case "alive":
          lastAlive.current = Date.now();
          return;
        case "leaving":
          setLost(true);
          return;
        case "size":
          // Raw heights below the minimum all clamp to it: no new render.
          if (message.height !== shownHeight.current) {
            shownHeight.current = message.height;
            setHeight(message.height);
          }
          setDrawn(message.drawn);
          return;
        case "error":
          setRuntimeError(true);
          return;
        case "prompt": {
          // A visual sends only while it has the focus and the user has just
          // acted on the page. Its script can take the focus back, but it
          // cannot make a user action: a click or key press in the frame is
          // what makes the page's user activation active.
          if (
            !send ||
            document.activeElement !== frame ||
            !navigator.userActivation?.isActive
          )
            return;
          const now = Date.now();
          if (now - lastPromptAt.current < WIDGET_PROMPT_INTERVAL_MS) return;
          lastPromptAt.current = now;
          // One user action allows one send: the next needs a new click
          // or Tab into the frame.
          frame.parentElement?.focus({ preventScroll: true });
          setUnsent(null);
          void send(message.text).then((sent) => {
            if (!sent) setUnsent(message.text);
          });
          return;
        }
        case "link": {
          // A link opens only after the user confirms it here, also in a
          // shared chat; the same user action gate as a message applies.
          if (
            document.activeElement !== frame ||
            !navigator.userActivation?.isActive
          )
            return;
          const now = Date.now();
          if (now - lastLinkAt.current < WIDGET_PROMPT_INTERVAL_MS) return;
          lastLinkAt.current = now;
          frame.parentElement?.focus({ preventScroll: true });
          setLink(message.url);
          return;
        }
      }
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [frame, mount, send]);

  // A hidden page slows the frame's timers, so only a visible page counts
  // the silence, from when it shows again.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- watches the frame heartbeat with a timer and restarts its deadline on visibility changes
  useEffect(() => {
    if (!ready || lost) return;
    const onVisibility = () => {
      if (document.visibilityState === "visible")
        lastAlive.current = Date.now();
    };
    const timer = setInterval(() => {
      if (
        document.visibilityState === "visible" &&
        Date.now() - lastAlive.current > WIDGET_ALIVE_TIMEOUT_MS
      )
        setLost(true);
    }, 1000);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [ready, lost]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- posts the streamed code to the live frame document
  useEffect(() => {
    if (!mount?.live || !ready || lost || rendered.current?.final) return;
    const final = state === "complete";
    const compatible = compatibleWidgetCode(code, window.location.origin);
    const markup = final ? compatible : partialWidgetMarkup(compatible);
    if (!final && markup === rendered.current?.markup) return;
    rendered.current = { markup, final };
    frame?.contentWindow?.postMessage(
      { type: "render", code: markup, final },
      "*"
    );
  }, [mount, ready, lost, state, code, frame]);

  // A theme change goes to the visual as a message, so it keeps its state.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- posts a theme change to the frame document after the page's theme class updates
  useEffect(() => {
    const key = `${mode} ${reducedMotion}`;
    if (!frame || !ready || frameTheme.current === key) return;
    // The page's theme class changes in an effect after this one.
    const request = requestAnimationFrame(() => {
      frameTheme.current = key;
      frame.contentWindow?.postMessage(
        {
          type: "theme",
          mode,
          variables: widgetThemeVariables(readThemeTokens(), mode),
          reducedMotion,
        },
        "*"
      );
    });
    return () => cancelAnimationFrame(request);
  }, [frame, ready, mode, reducedMotion]);

  const notice = lost
    ? t("notice.unavailable")
    : state === "failed"
      ? t("notice.failed")
      : state === "stopped"
        ? t("notice.stopped")
        : runtimeError
          ? t("notice.runtimeError")
          : null;

  // While the model writes a visual that shows nothing yet, such as an
  // empty element that a script fills at the end, a placeholder stands in.
  const drawing = state === "streaming" && !drawn && !lost;

  return (
    <div
      ref={setElement}
      data-testid="widget-card"
      data-state={state}
      // Takes the focus from the frame after each send.
      tabIndex={-1}
      className="answer-widget"
    >
      {drawing && <BlockLoader label={t("drawing")} />}
      {!lost &&
        (mount ? (
          <iframe
            key={mount.secret}
            ref={setFrame}
            title={title || t("label")}
            srcDoc={mount.srcDoc}
            // Scripts only: an opaque origin, with no forms, popups, dialogs
            // or navigation of the chat page.
            sandbox="allow-scripts"
            allow=""
            referrerPolicy="no-referrer"
            // Where supported, the browser holds the frame and any page it
            // navigates to to the visual's policy.
            {...{ csp: widgetContentPolicy(window.location.origin) }}
            className="answer-widget-frame"
            data-ready={ready || undefined}
            // Over the placeholder, so the frame keeps a size and draws.
            data-drawing={drawing || undefined}
            style={drawing ? undefined : { height }}
          />
        ) : (
          hasCode &&
          !drawing && <div style={{ height: WIDGET_MIN_HEIGHT }} aria-hidden />
        ))}
      {notice !== null && (
        <div role="status" className="answer-widget-notice">
          <SvgAlertCircle aria-hidden className="answer-widget-notice-icon" />
          <Text font="secondary-body" color="text-03">
            {notice}
          </Text>
        </div>
      )}
      {link !== null && (
        <div
          role="group"
          aria-label={t("link.title")}
          data-testid="widget-link"
          className="answer-widget-link"
        >
          <Text font="secondary-body" color="text-03">
            {t("link.title")}
          </Text>
          <span className="answer-widget-link-url">{link}</span>
          <div className="answer-widget-link-actions">
            <Button
              size="2xs"
              prominence="tertiary"
              onClick={() => setLink(null)}
            >
              {t("link.cancel")}
            </Button>
            <Button
              size="2xs"
              onClick={() => {
                window.open(link, "_blank", "noopener,noreferrer");
                setLink(null);
              }}
            >
              {t("link.open")}
            </Button>
          </div>
        </div>
      )}
      {unsent !== null && send && (
        <div role="status" className="answer-widget-notice">
          <SvgAlertCircle aria-hidden className="answer-widget-notice-icon" />
          <Text font="secondary-body" color="text-03">
            {t("sendFailed")}
          </Text>
          <Button
            size="2xs"
            prominence="tertiary"
            onClick={() => {
              const text = unsent;
              setUnsent(null);
              void send(text).then((sent) => {
                if (!sent) setUnsent(text);
              });
            }}
          >
            {t("retry")}
          </Button>
        </div>
      )}
    </div>
  );
});
