"use client";

import { Badge, Text } from "@opal/components";
import { Section } from "@opal/layouts";

export interface ParsedEndpointLine {
  method: string;
  /** The path without its query parameter names. */
  path: string;
  /** Empty when the operation has no summary. */
  summary: string;
}

/** Reads an endpoint line, `METHOD /path?query1&query2 Summary`, as the
 * server writes it. Null for a line in another shape. */
export function parseEndpointLine(line: string): ParsedEndpointLine | null {
  const match = /^\s*([A-Za-z]+)\s+(\/\S*)(?:\s+(.*))?$/.exec(line);
  if (!match) return null;
  const [, method = "", target = "", summary = ""] = match;
  return {
    method: method.toUpperCase(),
    path: target.split("?")[0] ?? target,
    summary: summary.trim(),
  };
}

/** The method tag and the path, on one line. */
export function EndpointMethodPath({
  method,
  path,
}: {
  method: string;
  path: string;
}) {
  return (
    <Section flexDirection="row" justifyContent="start" gap={2} height="auto">
      {/* A fixed width, so that the paths of a list align. */}
      <Section width={3.5} shrink={false} alignItems="start" height="auto">
        <Badge title={method} />
      </Section>
      <Text font="secondary-mono" color="text-03" maxLines={1} overflowTooltip>
        {path}
      </Text>
    </Section>
  );
}

/** One endpoint line, read-only: the summary over the method and the path. */
export default function EndpointLine({ line }: { line: string }) {
  const parsed = parseEndpointLine(line);
  if (!parsed) {
    return (
      <Text
        as="p"
        font="secondary-mono"
        color="text-03"
        maxLines={1}
        overflowTooltip
      >
        {line}
      </Text>
    );
  }
  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <Text
        as="p"
        font="main-ui-body"
        color="text-04"
        maxLines={1}
        overflowTooltip
      >
        {parsed.summary || parsed.path}
      </Text>
      <EndpointMethodPath method={parsed.method} path={parsed.path} />
    </Section>
  );
}
