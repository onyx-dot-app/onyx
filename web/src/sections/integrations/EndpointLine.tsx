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
  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      {parsed && (
        <Text
          as="p"
          font="main-ui-body"
          color="text-04"
          maxLines={1}
          overflowTooltip
        >
          {parsed.summary || parsed.path}
        </Text>
      )}
      <EndpointMethodPath line={line} />
    </Section>
  );
}
