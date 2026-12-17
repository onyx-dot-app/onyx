"use client";

import { useTranslations } from "next-intl";
import { Permission } from "@/lib/types";
import type { RichStr } from "@opal/types";
import { markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePermissionAuthority } from "@/lib/permissions/hooks";

/** The kind of model a feature needs. */
export type ModelKind =
  | "language"
  | "router"
  | "chat"
  | "decision"
  | "image"
  | "voice";

/** Whether the user can set up models on the AI Providers page. */
export function useManagesModels(): boolean {
  const authority = usePermissionAuthority(Permission.MANAGE_LLMS);
  return authority.isGlobalHolder || authority.isScopedManager;
}

/**
 * The tooltip of a feature that is off because no model of its kind is set
 * up. It says so, then what to do, which depends on the reader: someone who
 * manages the providers gets the link to AI Providers; anyone else is told to
 * ask their admin. One text for every such feature, so they read the same.
 */
export function useNoModelsTooltip(): (kind: ModelKind) => string | RichStr {
  const t = useTranslations("common.noModels");
  const manages = useManagesModels();
  return (kind) =>
    manages
      ? markdown(t("admin", { kind, url: ADMIN_ROUTES.AI_PROVIDERS.path }))
      : t("member", { kind });
}
