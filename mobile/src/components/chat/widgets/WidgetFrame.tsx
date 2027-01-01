import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  AccessibilityInfo,
  Alert,
  AppState,
  Platform,
  Share,
  useColorScheme,
  View,
} from "react-native";
import { WebView, type WebViewMessageEvent } from "react-native-webview";
import { randomUUID } from "expo-crypto";
import { File, Paths } from "expo-file-system";
import { varsDark, varsLight } from "@onyx-ai/shared/native";
import {
  type WidgetDiagram,
  type WidgetTheme,
  buildWidgetDocument,
  compatibleWidgetCode,
  parseWidgetPayload,
  partialWidgetMarkup,
  widgetThemeVariables,
  WIDGET_MIN_HEIGHT,
  WIDGET_PROMPT_INTERVAL_MS,
} from "@onyx-ai/shared/widgets";
import { getInstanceUrl } from "@/api/config";
import type { WidgetContent } from "@/chat/messageProcessor";
import { openUrl } from "@/chat/openSource";
import { Text } from "@/components/ui/text";
import { ShimmerText } from "@/components/chat/timeline/ShimmerText";
import { toast } from "@/hooks/useToast";
import { useReducedMotion } from "@/hooks/useReducedMotion";

// Android Fabric requires an array. The iOS wrapper checks its identity.
const NO_DATA_DETECTORS: "none"[] = ["none"];
const heights = new Map<string, number>();
const TIMEOUT_MS = 5000;
// The data of the largest chart fits: 240 labels of 2,048 characters.
const MAX_MESSAGE_CHARACTERS = 1_000_000;
const systemTokens: Record<string, string> = {
  "font-interface": "-apple-system, Roboto, system-ui, sans-serif",
  "font-dm-mono": "ui-monospace, Menlo, monospace",
  "font-ibm-plex-serif": "Georgia, serif",
  "radius-12": "12px",
};

function variables(mode: "light" | "dark") {
  const tokens = mode === "dark" ? varsDark : varsLight;
  return widgetThemeVariables(
    (name) => systemTokens[name] ?? tokens["--" + name] ?? "",
    mode,
  );
}
const themes = { light: variables("light"), dark: variables("dark") };

// Android shares text only. iOS shares the file.
async function shareCsv(name: string, text: string) {
  try {
    if (Platform.OS !== "ios") {
      await Share.share({ title: name, message: text });
      return;
    }
    const file = new File(Paths.cache, name);
    file.create({ overwrite: true });
    file.write(text);
    await Share.share({ url: file.uri });
  } catch {
    toast.error("Could not share the data");
  }
}

export type VisualProps = WidgetContent & {
  cacheKey: string;
  /** The code is a Mermaid diagram or a DIL card, not HTML. */
  diagram?: WidgetDiagram;
  onDiagramError?: () => void;
  /** The message that a DIL card answers. */
  question?: string;
};
type FrameProps = VisualProps & {
  /** The values of a DIL card, for a document that starts now. */
  cardState?: string;
  onCardState?: (state: string) => void;
  zoom: boolean;
  onUnavailable: () => void;
  onPrompt?: (text: string) => void;
};

export function Notice({ children }: { children: string }) {
  useEffect(() => {
    if (Platform.OS === "ios")
      AccessibilityInfo.announceForAccessibility(children);
  }, [children]);
  return (
    <Text
      accessibilityLiveRegion="polite"
      color="text-03"
      font="secondary-body"
    >
      {children}
    </Text>
  );
}

export function WidgetFrame(props: FrameProps) {
  const [attempt, setAttempt] = useState(0);
  const { onDiagramError } = props;
  const onLost = useCallback(() => {
    if (attempt && onDiagramError) onDiagramError();
    else setAttempt(attempt + 1);
  }, [attempt, onDiagramError]);
  if (attempt > 1) return <Notice>This visual is unavailable.</Notice>;
  return <FrameDocument key={attempt} {...props} onLost={onLost} />;
}

// Each document owns one secret and one snapshot. All later updates use the bridge.
function FrameDocument({
  code,
  status,
  title,
  cacheKey,
  zoom,
  diagram,
  question,
  cardState,
  onCardState,
  onDiagramError,
  onUnavailable,
  onPrompt,
  onLost,
}: FrameProps & { onLost: () => void }) {
  const frame = useRef<WebView>(null);
  // Native alerts can outlive this document or its current chat settings.
  const livePrompt = useRef(onPrompt);
  useLayoutEffect(() => {
    livePrompt.current = onPrompt;
    return () => {
      livePrompt.current = undefined;
    };
  }, [onPrompt]);

  const mode = useColorScheme() === "dark" ? "dark" : "light";
  const reducedMotion = useReducedMotion();
  const [mount] = useState(() => {
    const instance = new URL(getInstanceUrl());
    // The path is embedded in CSP, HTML attributes and script strings. Keep
    // existing percent escapes and encode delimiters in each path component.
    const path = instance.pathname
      .replace(/\/+$/, "")
      .replace(
        /[^A-Za-z0-9._~%/-]/g,
        (char) => "%" + char.charCodeAt(0).toString(16).toUpperCase(),
      );
    const assetBase = instance.origin + path;
    const secret = randomUUID();
    const live = status !== "complete";
    const theme: WidgetTheme = {
      mode,
      variables: themes[mode],
      reducedMotion,
    };
    const html = buildWidgetDocument({
      code,
      assetBase,
      secret,
      live,
      theme,
      native: true,
      zoom,
      diagram,
      question,
      cardState,
    });
    return { source: { html }, assetBase, secret, live, theme };
  });
  const [height, setHeight] = useState(
    () => heights.get(cacheKey) ?? WIDGET_MIN_HEIGHT,
  );
  const [ready, setReady] = useState(false);
  const [drawn, setDrawn] = useState(false);
  const [error, setError] = useState(false);
  const initialLoad = useRef(true);
  const lastAlive = useRef(0);
  const touch = useRef(-Infinity);
  const lastAction = useRef(-Infinity);
  const sentTheme = useRef(mount.theme);
  const rendered = useRef({ time: -Infinity, markup: "", final: false });

  useEffect(() => {
    if (!ready) {
      const timer = setTimeout(onLost, TIMEOUT_MS);
      return () => clearTimeout(timer);
    }
    const subscription = AppState.addEventListener("change", (state) => {
      if (state === "active") lastAlive.current = Date.now();
    });
    const timer = setInterval(() => {
      if (
        AppState.currentState === "active" &&
        Date.now() - lastAlive.current > TIMEOUT_MS
      )
        onLost();
    }, 1000);
    return () => {
      subscription.remove();
      clearInterval(timer);
    };
  }, [ready, onLost]);

  useEffect(() => {
    if (
      !ready ||
      (mode === sentTheme.current.mode &&
        reducedMotion === sentTheme.current.reducedMotion)
    )
      return;
    sentTheme.current = { mode, variables: themes[mode], reducedMotion };
    frame.current?.postMessage(
      JSON.stringify({ type: "theme", ...sentTheme.current }),
    );
  }, [ready, mode, reducedMotion]);

  useEffect(() => {
    if (!mount.live || !ready || rendered.current.final) return;
    const final = status === "complete";
    function render() {
      const compatible = compatibleWidgetCode(code, mount.assetBase);
      const markup = final ? compatible : partialWidgetMarkup(compatible);
      if (!final && markup === rendered.current.markup) return;
      rendered.current = { time: Date.now(), markup, final };
      frame.current?.postMessage(
        JSON.stringify({ type: "render", code: markup, final }),
      );
    }
    const delay = rendered.current.time + 100 - Date.now();
    if (final || delay <= 0) return render();
    const timer = setTimeout(render, delay);
    return () => clearTimeout(timer);
  }, [mount, ready, status, code]);

  function receive({ nativeEvent: { data } }: WebViewMessageEvent) {
    if (typeof data !== "string" || data.length > MAX_MESSAGE_CHARACTERS)
      return;
    let payload: unknown;
    try {
      payload = JSON.parse(data);
    } catch {
      return;
    }
    const message = parseWidgetPayload(payload, mount.secret, URL);
    if (!message) return;
    switch (message.type) {
      case "ready":
      case "alive":
        lastAlive.current = Date.now();
        if (message.type === "ready") setReady(true);
        return;
      case "unavailable":
        return onUnavailable();
      case "leaving":
        return onLost();
      case "error":
        if (onDiagramError) onDiagramError();
        else setError(true);
        return;
      case "size": {
        setDrawn(message.drawn);
        if (zoom || !message.drawn || message.height === height) return;
        setHeight(message.height);
        heights.set(cacheKey, message.height);
        if (heights.size > 200) heights.delete(heights.keys().next().value!);
        return;
      }
      case "cardState":
        if (diagram === "dil") onCardState?.(message.json);
        return;
      case "csv":
      case "link":
      case "prompt": {
        const now = Date.now();
        const age = now - touch.current;
        touch.current = -Infinity;
        if (
          (!message.keyboard && (age < 0 || age > 1000)) ||
          now - lastAction.current < WIDGET_PROMPT_INTERVAL_MS
        )
          return;
        lastAction.current = now;
        if (message.type === "prompt") {
          if (!onPrompt) return;
          // A WebView key event has no native touch. Only the native button can authorize it.
          if (message.keyboard)
            Alert.alert("Send this message?", message.text, [
              { text: "Cancel", style: "cancel" },
              {
                text: "Send",
                onPress: () => livePrompt.current?.(message.text),
              },
            ]);
          else onPrompt(message.text);
        } else if (message.type === "csv") {
          if (diagram === "dil") void shareCsv(message.name, message.text);
        } else
          Alert.alert("Open this link?", message.url, [
            { text: "Cancel", style: "cancel" },
            { text: "Open", onPress: () => openUrl(message.url) },
          ]);
      }
    }
  }

  return (
    <View style={zoom ? { flex: 1 } : undefined}>
      <View
        style={zoom ? { flex: 1 } : undefined}
        onTouchEnd={() => {
          touch.current = Date.now();
        }}
      >
        <WebView
          ref={frame}
          accessibilityLabel={title.replace(/_/g, " ") || "Visual"}
          source={mount.source}
          containerStyle={zoom ? { flex: 1 } : { flex: 0, height }}
          style={{ backgroundColor: "transparent" }}
          onMessage={receive}
          // Unmatched schemes go straight to Linking. Route every URL through our gate.
          originWhitelist={["*"]}
          onShouldStartLoadWithRequest={({ url }) => {
            if (!initialLoad.current || url !== "about:blank") return false;
            initialLoad.current = false;
            return true;
          }}
          onLoadStart={() => {
            initialLoad.current = false;
          }}
          onOpenWindow={() => {}}
          onContentProcessDidTerminate={onLost}
          onRenderProcessGone={onLost}
          onError={onLost}
          thirdPartyCookiesEnabled={false}
          sharedCookiesEnabled={false}
          domStorageEnabled={false}
          setSupportMultipleWindows={false}
          javaScriptCanOpenWindowsAutomatically={false}
          allowsLinkPreview={false}
          dataDetectorTypes={NO_DATA_DETECTORS}
          allowsBackForwardNavigationGestures={false}
          allowFileAccess={false}
          allowFileAccessFromFileURLs={false}
          allowUniversalAccessFromFileURLs={false}
          geolocationEnabled={false}
          mixedContentMode="never"
          mediaCapturePermissionGrantType="deny"
          keyboardDisplayRequiresUserAction
          webviewDebuggingEnabled={__DEV__}
          textZoom={100}
          setBuiltInZoomControls={zoom}
          setDisplayZoomControls={false}
          scrollEnabled={zoom}
          bounces={false}
          nestedScrollEnabled={false}
          overScrollMode="never"
          showsVerticalScrollIndicator={zoom}
          showsHorizontalScrollIndicator={zoom}
        />
        {status === "streaming" && !drawn && (
          <View pointerEvents="none" className="absolute left-0 top-0">
            <ShimmerText>Drawing</ShimmerText>
          </View>
        )}
      </View>
      {error && <Notice>Part of this visual could not load.</Notice>}
    </View>
  );
}
