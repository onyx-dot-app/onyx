"use client";

import type {
  SandboxNodeStatus,
  SandboxStatus,
  SandboxToolsOffReason,
} from "@onyx-ai/shared/api";
import { useFormatter, useNow, useTranslations } from "next-intl";
import {
  Badge,
  Card,
  CopyButton,
  EmptyMessageCard,
  MessageCard,
  Spacer,
  Text,
} from "@opal/components";
import { Content, Section } from "@opal/layouts";
import { CardLoader } from "@opal/loaders";
import { SvgAlertTriangle, SvgCheckCircle } from "@opal/icons";
import { useSandboxStatus } from "@/lib/sandbox-status/hooks";
import ColumnLabels from "@/views/admin/ServiceStatusPage/ColumnLabels";
import Stat from "@/views/admin/ServiceStatusPage/Stat";
import ValueWithUnit from "@/views/admin/ServiceStatusPage/ValueWithUnit";

const OFF_REASON_KEYS = {
  RUNTIME_WITHOUT_FIRECRACKER: "runtimeWithoutFirecracker",
  TEMPLATE_NOT_CONFIGURED: "templateNotConfigured",
  NO_REGISTERED_NODE: "noRegisteredNode",
  NO_LIVE_NODE_WITH_TEMPLATE: "noLiveNodeWithTemplate",
  NODE_STATE_UNREADABLE: "nodeStateUnreadable",
} as const satisfies Record<SandboxToolsOffReason, string>;

/** Only these runtimes place sandboxes on registered KVM nodes. */
function usesNodes(status: SandboxStatus): boolean {
  return status.runtime === "auto" || status.runtime === "firecracker";
}

interface SummaryProps {
  status: SandboxStatus;
}

function Summary({ status }: SummaryProps) {
  const t = useTranslations("admin.serviceStatus.sandbox.summary");
  const tReasons = useTranslations("admin.serviceStatus.sandbox.reasons");
  const backend = status.new_sandbox_backend;

  function description(): string {
    if (status.tools_off_reason) {
      return tReasons(OFF_REASON_KEYS[status.tools_off_reason]);
    }
    if (backend === "container") return t("containerDescription");
    return status.runtime === "firecracker"
      ? t("firecrackerAlwaysDescription")
      : t("firecrackerDescription");
  }

  // With auto, Firecracker is the first choice, so say why containers serve.
  function firecrackerHint(): string | null {
    if (status.runtime !== "auto" || backend !== "container") return null;
    if (status.firecracker_off_reason) {
      return tReasons(OFF_REASON_KEYS[status.firecracker_off_reason]);
    }
    // Without a reason, nodes serve the template but each one drains.
    return tReasons("nodesDraining");
  }
  const hint = firecrackerHint();
  // Counts from a node that does not report are old, so leave them out.
  const live = status.nodes.filter((node) => node.live);
  const vms = live.reduce((sum, node) => sum + (node.vm_count ?? 0), 0);
  const unreported = live.filter((node) => node.vm_count === null).length;

  return (
    <Card border="solid" rounding={4} padding={4}>
      <Section flexDirection="row" gap={2} alignItems="start" width="full">
        {/* min-w-0: a long template tag truncates instead of widening the column. */}
        <Section gap={0.5} alignItems="start" width="full" className="min-w-0">
          <Text as="p" font="secondary-action" color="text-04">
            {t("status")}
          </Text>
          <Badge
            title={status.tools_offered ? t("toolsOn") : t("toolsOff")}
            icon={status.tools_offered ? SvgCheckCircle : SvgAlertTriangle}
            color={status.tools_offered ? "success" : "warning"}
            size={6}
          />
          <Text as="p" font="secondary-body" color="text-03">
            {description()}
          </Text>
          {hint && (
            <Text as="p" font="secondary-body" color="text-03">
              {hint}
            </Text>
          )}
          {usesNodes(status) && (
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {status.template
                ? t("template", { template: status.template })
                : t("noTemplate")}
            </Text>
          )}
        </Section>
        <Section gap={1} alignItems="start" width="full">
          <Stat label={t("runtime")} value={status.runtime} />
          <Stat
            label={t("backend")}
            value={
              backend === "firecracker"
                ? t("backendFirecracker")
                : backend === "container"
                  ? t("backendContainer")
                  : t("backendNone")
            }
          />
        </Section>
        <Section gap={1} alignItems="start" width="full">
          {usesNodes(status) && (
            <>
              <Stat
                label={t("liveNodes")}
                value={String(live.length)}
                unit={t("ofTotal", { total: status.nodes.length })}
              />
              <Stat
                label={t("vms")}
                value={String(vms)}
                unit={
                  unreported
                    ? t("vmsUnreported", { count: unreported })
                    : undefined
                }
              />
            </>
          )}
        </Section>
      </Section>
    </Card>
  );
}

interface NodeRowProps {
  node: SandboxNodeStatus;
  /** When the browser got the status, in epoch ms. */
  readAt: number;
  /** The current time, in epoch ms. */
  now: number;
}

function NodeRow({ node, readAt, now }: NodeRowProps) {
  const t = useTranslations("admin.serviceStatus.sandbox.nodes");
  const format = useFormatter();
  return (
    <Card
      border="solid"
      rounding={4}
      padding={3}
      data-testid="sandbox-status-node"
    >
      <Section flexDirection="row" gap={2} alignItems="start" width="full">
        <Section gap={0.25} alignItems="start" width="full" className="min-w-0">
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0}
            alignItems="center"
            width="full"
            className="min-w-0"
          >
            <Text
              as="p"
              font="main-ui-action"
              color="text-04"
              maxLines={1}
              overflowTooltip
            >
              {node.node_id}
            </Text>
            <CopyButton
              getCopyText={() => node.node_id}
              tooltip={t("copyName", { name: node.node_id })}
              size="xs"
            />
          </Section>
          <Section
            flexDirection="row"
            justifyContent="start"
            gap={0.25}
            alignItems="center"
            width="full"
            wrap
          >
            <Badge
              title={node.live ? t("live") : t("stale")}
              color={node.live ? "success" : "error"}
            />
            {node.draining && <Badge title={t("draining")} color="warning" />}
            <Badge
              title={node.has_template ? t("hasTemplate") : t("noTemplate")}
              color={node.has_template ? "success" : "warning"}
            />
          </Section>
          {node.agent_version !== null && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("agentVersion", { version: node.agent_version })}
            </Text>
          )}
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            maxLines={1}
            overflowTooltip
          >
            {node.templates.length
              ? t("templates", { templates: node.templates.join(", ") })
              : t("noTemplates")}
          </Text>
        </Section>
        <Section gap={0.25} alignItems="start" width="full">
          {node.vm_count === null ? (
            <Text as="p" font="secondary-body" color="text-03">
              {t("neverReported")}
            </Text>
          ) : (
            <ValueWithUnit
              size="row"
              value={String(node.vm_count)}
              // 0 is no cap.
              unit={
                node.max_vms ? t("ofCap", { cap: node.max_vms }) : undefined
              }
            />
          )}
        </Section>
        <Section gap={0.25} alignItems="start" width="full">
          <Text as="p" font="main-ui-body" color="text-04">
            {node.last_report_age_seconds === null
              ? t("neverReported")
              : // The age keeps counting after the read, also while reads fail.
                format.relativeTime(
                  new Date(readAt - node.last_report_age_seconds * 1000),
                  new Date(Math.max(now, readAt))
                )}
          </Text>
        </Section>
      </Section>
    </Card>
  );
}

interface NodeRowsProps {
  nodes: SandboxNodeStatus[];
  readAt: number;
}

function NodeRows({ nodes, readAt }: NodeRowsProps) {
  const t = useTranslations("admin.serviceStatus.sandbox.nodes");
  const now = useNow({ updateInterval: 5_000 }).getTime();
  return (
    <Section gap={3} alignItems="stretch" width="full">
      <ColumnLabels title={t("title")} labels={[t("vms"), t("lastReport")]} />
      <Section gap={2} alignItems="stretch" width="full">
        {nodes.length ? (
          nodes.map((node) => (
            <NodeRow key={node.node_id} node={node} readAt={readAt} now={now} />
          ))
        ) : (
          <EmptyMessageCard title={t("empty")} />
        )}
      </Section>
    </Section>
  );
}

/** Where chat sandboxes run, why chats do not get them, and the KVM nodes. */
export default function SandboxSection() {
  const t = useTranslations("admin.serviceStatus.sandbox");
  const { data, error } = useSandboxStatus();

  return (
    <Section gap={2} alignItems="stretch" width="full">
      <Content font="main-content-emphasis" title={t("title")} />
      {!data && error ? (
        <MessageCard
          variant="error"
          title={t("loadFailed")}
          description={error.info?.detail}
        />
      ) : !data ? (
        <CardLoader descriptionLines={2} />
      ) : (
        <>
          {/* A failed background read keeps the last status. */}
          {error && (
            <MessageCard
              variant="warning"
              title={t("refreshFailed")}
              description={t("refreshFailedDescription")}
            />
          )}
          <Summary status={data.status} />
          {usesNodes(data.status) && (
            <>
              <Spacer rem={0.5} />
              <NodeRows nodes={data.status.nodes} readAt={data.readAt} />
            </>
          )}
        </>
      )}
    </Section>
  );
}
