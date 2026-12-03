import {
  SvgSlack,
  SvgLinear,
  SvgGmail,
  SvgGitHub,
  SvgGoogleCalendar,
  SvgGoogleDrive,
  SvgHubSpot,
  SvgNotion,
  SvgZendesk,
} from "@opal/logos";
import { SvgPlug } from "@opal/icons";
import { IconFunctionComponent } from "@opal/types";

// Mirrors `onyx.db.enums.ExternalAppType` on the backend.
export const EXTERNAL_APP_TYPES = [
  "SLACK",
  "GOOGLE_CALENDAR",
  "GOOGLE_DRIVE",
  "GMAIL",
  "LINEAR",
  "GITHUB",
  "HUBSPOT",
  "NOTION",
  "ZENDESK",
  "CUSTOM",
] as const;

export type ExternalAppType = (typeof EXTERNAL_APP_TYPES)[number];

const _BUILT_IN_LOGOS: Partial<Record<ExternalAppType, IconFunctionComponent>> =
  {
    SLACK: SvgSlack,
    GOOGLE_CALENDAR: SvgGoogleCalendar,
    GOOGLE_DRIVE: SvgGoogleDrive,
    GMAIL: SvgGmail,
    LINEAR: SvgLinear,
    GITHUB: SvgGitHub,
    HUBSPOT: SvgHubSpot,
    NOTION: SvgNotion,
    ZENDESK: SvgZendesk,
  };

/** Logo for a known `app_type`, with a generic fallback for CUSTOM /
 * unknown types so the UI never breaks on a new backend provider the
 * frontend hasn't been redeployed for. */
export function getAppTypeLogo(
  app_type: ExternalAppType
): IconFunctionComponent {
  return _BUILT_IN_LOGOS[app_type] ?? SvgPlug;
}

/** The logo of an integration made from a preset, or null for a custom one,
 * which has no logo of its own. */
export function integrationLogo(
  presetId: string | null
): IconFunctionComponent | null {
  const type = appType(presetId);
  return type === "CUSTOM" ? null : getAppTypeLogo(type);
}

/** The integration a chat tool belongs to, read from the tool's qualified
 * name (`mcp__<id>__`, `custom__<id>__` or `app__<id>__`). Saved chats keep
 * these names. Null for any other tool. */
export function toolNameIntegrationId(toolName: string): number | null {
  const id = /^(?:mcp|custom|app)__(\d+)__/.exec(toolName)?.[1];
  return id === undefined ? null : Number(id);
}

/** Whether a qualified chat tool name is an MCP server's tool. */
export function isMcpToolName(toolName: string): boolean {
  return toolName.startsWith("mcp__");
}

// Keep in sync with backend Pydantic models in
// `backend/onyx/external_apps/models.py`.

// Mirrors `onyx.db.enums.ActionPolicy` on the backend.
export type ActionPolicy = "ALWAYS" | "ASK" | "DENY";

export function appType(presetId: string | null): ExternalAppType {
  return EXTERNAL_APP_TYPES.find((type) => type === presetId) ?? "CUSTOM";
}
