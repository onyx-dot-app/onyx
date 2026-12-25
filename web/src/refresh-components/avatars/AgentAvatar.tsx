"use client";

import type { AvatarAgent } from "@/lib/agents/types";
import { buildAgentAvatarUrl } from "@/lib/agents/utils";
import { SvgOnyxLogo } from "@opal/logos";
import { useSettings } from "@/lib/settings/hooks";
import { DEFAULT_AVATAR_SIZE_PX, DEFAULT_AGENT_ID } from "@/lib/constants";
import CustomAgentAvatar from "@/refresh-components/avatars/CustomAgentAvatar";
import Image from "next/image";
import { useTranslations } from "next-intl";

export interface AgentAvatarProps {
  agent: AvatarAgent;
  size?: number;
}

export default function AgentAvatar({
  agent,
  size = DEFAULT_AVATAR_SIZE_PX,
  ...props
}: AgentAvatarProps) {
  const t = useTranslations("common.agentAvatar");
  const { enterprise: enterpriseSettings } = useSettings();

  if (agent.id === DEFAULT_AGENT_ID) {
    return enterpriseSettings?.use_custom_logo ? (
      <div
        className="aspect-square rounded-full overflow-hidden relative"
        style={{ height: size, width: size }}
      >
        <Image
          alt={t("logo.alt")}
          src="/api/enterprise-settings/logo"
          fill
          className="object-cover object-center"
          sizes={`${size}px`}
        />
      </div>
    ) : (
      <SvgOnyxLogo size={size} className="shrink-0" />
    );
  }

  return (
    <CustomAgentAvatar
      name={agent.name}
      src={
        agent.uploaded_image_id
          ? buildAgentAvatarUrl(agent.id, agent.uploaded_image_id)
          : undefined
      }
      iconName={agent.icon_name ?? undefined}
      size={size}
      {...props}
    />
  );
}
