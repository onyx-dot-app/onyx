import { BearerImage } from "@/components/ui/BearerImage";

interface AgentImageProps {
  agentId: number;
  size: number;
}

export function AgentImage({ agentId, size }: AgentImageProps) {
  return <BearerImage path={`/persona/${agentId}/avatar`} size={size} />;
}
