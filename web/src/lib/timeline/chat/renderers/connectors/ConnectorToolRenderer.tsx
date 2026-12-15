import { type ComponentProps, useEffect } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import {
  isFailedCustomToolDelta,
  readCustomToolCall,
  PacketType,
  type CustomToolPacket,
  type IntegrationConnected,
  type Packet,
} from "@/app/app/services/streamingModels";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import {
  connectTarget,
  readToolQuestions,
  saysConnected,
} from "@/lib/chat/toolQuestions";
import { isJsonObject, type JsonValue } from "@/lib/json";
import type {
  MessageRenderer,
  RendererResult,
} from "@/lib/timeline/chat/message/messageComponents/types";
import { STEP_ICONS } from "@/lib/timeline/icons";

type ConnectorToolKind = "search" | "suggest" | "auth";

/** The connector directory functions of each model family, by the name the
 *  model calls them (backend `connectors/connector_tools.py`). */
const CONNECTOR_TOOLS: ReadonlyMap<string, ConnectorToolKind> = new Map([
  ["search_plugins", "search"],
  ["SearchMcpRegistry", "search"],
  ["suggest_plugins", "suggest"],
  ["SuggestConnectors", "suggest"],
  ["request_connector_auth", "auth"],
]);

type AppState = "connected" | "not_connected" | "not_available" | "not_set_up";

const APP_STATES: ReadonlySet<string> = new Set<AppState>([
  "connected",
  "not_connected",
  "not_available",
  "not_set_up",
]);

function isAppState(state: JsonValue | undefined): state is AppState {
  return typeof state === "string" && APP_STATES.has(state);
}

interface DirectoryApp {
  name: string;
  state: AppState | null;
}

function connectorTool(
  packets: readonly Packet[]
): ConnectorToolKind | undefined {
  for (const { obj } of packets) {
    if (obj.type === PacketType.CUSTOM_TOOL_START)
      return CONNECTOR_TOOLS.get(obj.tool_name);
  }
  return undefined;
}

export function isConnectorToolPacket(packet: Packet): boolean {
  return connectorTool([packet]) !== undefined;
}

/** The apps of a result: a search's matches or an offer's apps. Each shape
 *  names its list and an app's state in its own way. */
function directoryApps(data: JsonValue | undefined): DirectoryApp[] {
  if (!isJsonObject(data)) return [];
  const list = data.plugins ?? data.results ?? data.connectors ?? data.apps;
  if (!Array.isArray(list)) return [];
  return list.flatMap((item): DirectoryApp[] => {
    if (!isJsonObject(item) || typeof item.name !== "string") return [];
    const state = item.state ?? item.installState;
    return [
      {
        name: stripBidiControls(item.name),
        state: isAppState(state) ? state : null,
      },
    ];
  });
}

/** The text of a result that refused the call, such as an unknown app id. */
function refusal(data: JsonValue | undefined): string | null {
  return isJsonObject(data) && typeof data.error === "string"
    ? data.error
    : null;
}

/**
 * A connector directory call as its own step: a search of the apps, or an
 * offer of apps to connect. The offer's cards wait in the requests dock, so
 * the step shows the app names only. An app that the user chose not to
 * connect adds a line after the step, from the card's answer: the saved one,
 * or this client's own until the saved one arrives.
 */
export function ConnectorToolRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<CustomToolPacket, {}>>) {
  const t = useTranslations("chat.messages.timeline.connectors");
  const tConnect = useTranslations("chat.messages.toolConnect");
  const format = useFormatter();
  const kind = connectorTool(packets) ?? "search";
  const { failed: callFailed, isComplete } = readCustomToolCall(packets);
  let data: JsonValue | undefined;
  for (const { obj } of packets) {
    if (
      obj.type === PacketType.CUSTOM_TOOL_DELTA &&
      !isFailedCustomToolDelta(obj)
    )
      data = obj.data;
  }
  const refused = refusal(data);
  const failed = callFailed || refused !== null;
  const apps = directoryApps(data);
  const offers = readToolQuestions(packets).entries.flatMap((entry) => {
    const target = connectTarget(entry.request);
    return target === null ? [] : [{ entry, target }];
  });
  const localAnswers = useToolRequestUi((state) => state.localAnswers);

  useEffect(() => {
    if (isComplete) onComplete();
  }, [isComplete, onComplete]);

  const names = format.list(apps.map((app) => app.name));
  const done = failed
    ? t(`${kind}.failed`)
    : kind === "search"
      ? t("search.doneUnnamed")
      : apps.length === 0
        ? t(`${kind}.doneUnnamed`)
        : t(`${kind}.done`, { names });

  const dismissed = offers.flatMap(({ entry, target }): RendererResult[] => {
    const local = localAnswers.get(entry.request.question_request_id);
    const answers =
      entry.resolution?.outcome === "answered"
        ? entry.resolution.answers
        : local?.kind === "answered"
          ? local.answers
          : null;
    if (answers == null || answers.length === 0 || saysConnected(answers))
      return [];
    return [
      {
        icon: STEP_ICONS.notConnected,
        status: tConnect("step.dismissed", {
          name: stripBidiControls(target.name),
        }),
        supportsCollapsible: false,
        timelineLayout: "timeline",
        content: null,
      },
    ];
  });

  return children([
    {
      icon: STEP_ICONS.connect,
      status: t(`${kind}.running`),
      // A call that never ended keeps its running title.
      doneStatus: isComplete || failed ? done : null,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      content:
        refused !== null ? (
          <Text as="p" font="secondary-body" color="text-03">
            {refused}
          </Text>
        ) : !isComplete || failed ? null : apps.length === 0 ? (
          <Text as="p" font="secondary-body" color="text-03">
            {t("noApps")}
          </Text>
        ) : (
          <Section gap={0.25} alignItems="stretch" height="auto">
            {apps.map((app, index) => (
              <Section
                key={index}
                flexDirection="row"
                justifyContent="between"
                gap={1}
                height="auto"
              >
                <Text font="secondary-body" color="text-04" maxLines={1}>
                  {app.name}
                </Text>
                {app.state !== null && (
                  <Text font="secondary-body" color="text-03" maxLines={1}>
                    {t(`state.${app.state}`)}
                  </Text>
                )}
              </Section>
            ))}
          </Section>
        ),
    },
    ...dismissed,
  ]);
}

/** "Connected <App>": the step after it read the user's connection, so the
 *  agent learned of it there. */
export function IntegrationConnectedRenderer({
  packets,
  onComplete,
  children,
}: ComponentProps<MessageRenderer<Packet, {}>>) {
  const t = useTranslations("chat.messages.toolConnect");
  const connected = packets.find(
    (packet): packet is Packet & { obj: IntegrationConnected } =>
      packet.obj.type === PacketType.INTEGRATION_CONNECTED
  )?.obj;
  useEffect(() => {
    onComplete();
  }, [onComplete]);
  return children([
    {
      icon: STEP_ICONS.connect,
      status: t("step.connected", {
        name: stripBidiControls(connected?.name ?? ""),
      }),
      supportsCollapsible: false,
      timelineLayout: "timeline",
      content: null,
    },
  ]);
}

export function isIntegrationConnectedPacket(packet: Packet): boolean {
  return packet.obj.type === PacketType.INTEGRATION_CONNECTED;
}
