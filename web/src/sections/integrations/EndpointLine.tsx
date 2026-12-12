"use client";

import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  EndpointMethodPath,
  readEndpointLine,
} from "@/sections/integrations/RestEndpointFields";

/** One endpoint line, read-only: the summary over the method and the path. */
export default function EndpointLine({ line }: { line: string }) {
  const parsed = readEndpointLine(line);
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
