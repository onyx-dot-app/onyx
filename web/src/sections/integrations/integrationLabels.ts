"use client";

import { useMemo } from "react";
import { useTranslations } from "next-intl";
import type { BadgeProps } from "@opal/components";
import { SvgCodeFile, SvgServer } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import {
  INTEGRATION_STATE_REASONS,
  type AdminIntegration,
  type IntegrationAvailability,
  type IntegrationAccess,
  type IntegrationShape,
  type IntegrationStateReason,
} from "@/lib/integrations/types";
import { needUnmet } from "@/lib/plugins/needs";

export const INTEGRATION_SHAPE_ICONS: Record<
  IntegrationShape,
  IconFunctionComponent
> = {
  mcp_server: SvgServer,
  openapi: SvgCodeFile,
  graphql: SvgCodeFile,
};

// The reasons that only someone who can set the integration up fixes. A
// member reads "Ask your admin…"; that user gets Set up.
const SETUP_REASONS: readonly IntegrationStateReason[] = [
  "not_set_up",
  "missing_client",
  "missing_header_template",
  "organization_not_connected",
];

// The reasons whose copy is generic, so the service's own words help.
const SERVICE_WORD_REASONS: readonly IntegrationStateReason[] = [
  "sign_in_revoked",
  "organization_not_connected",
];

/** What an admin sees of an integration: Needs setup until the setup is
 * done, then its access for everyone. */
type AdminState = IntegrationAvailability | "needs_setup";

const ADMIN_STATE_COLORS: Record<AdminState, BadgeProps["color"]> = {
  needs_setup: "warning",
  off: "default",
  available: "success",
  required: "info",
};

export function useKindBadge(shape: IntegrationShape): BadgeProps {
  const t = useTranslations("customize.integrations.kind");
  return { title: t(shape), size: 5 };
}

/** The copy of the states and reason codes that the server computes. Every
 * surface shows the same words for the same code. A code that this client
 * does not know shows the service's message instead. */
export function useIntegrationStateCopy() {
  const t = useTranslations("integrations.state");
  // ICU select needs a known value; an unknown code reads as "other".
  const known = (reason: IntegrationStateReason | null): string =>
    reason !== null && INTEGRATION_STATE_REASONS.includes(reason)
      ? reason
      : "other";
  return useMemo(() => {
    /** One sentence on why the user is not connected, or null. Not available
     * always says what to ask the admin. */
    const memberReason = (
      access: Pick<IntegrationAccess, "state" | "reason"> & {
        message?: string | null;
      }
    ): string | null => {
      if (!needUnmet(access)) return null;
      const reason = known(access.reason);
      const text = t("memberReason", { reason });
      if (text) return text;
      if (reason === "other" && access.message) return access.message;
      return access.state === "not_available"
        ? t("memberReason", { reason: "not_set_up" })
        : null;
    };
    return {
      memberLabel: (state: IntegrationAccess["state"]) =>
        t("member", { state }),
      /** The one text color of a member state on every surface. */
      memberColor: (state: IntegrationAccess["state"]) =>
        state === "connected"
          ? ("status-success-05" as const)
          : ("text-03" as const),
      /** Only setup fixes this state: a user who can set it up gets Set up in
       * place of the "Ask your admin" line. */
      needsSetup: (access: Pick<IntegrationAccess, "state" | "reason">) =>
        access.state === "not_available" &&
        (access.reason === null || SETUP_REASONS.includes(access.reason)),
      memberReason,
      /** The one text color of a member reason on every surface. Only a new
       * Onyx sign-in fixes an Onyx login that does not work, so it shows as
       * an error. */
      memberReasonColor: (reason: IntegrationStateReason | null) =>
        reason === "onyx_login_unavailable"
          ? ("status-error-05" as const)
          : ("text-03" as const),
      adminLabel: (state: AdminState) => t("admin", { state }),
      /** The access for everyone. Off reads as private: only the users and
       * groups that get it use it. An integration created private gives
       * its creator a user grant; a later change to private does not. */
      everyoneLabel: (state: IntegrationAvailability) =>
        t("everyone", { state }),
      adminBadge: (state: AdminState): BadgeProps => ({
        title: t("admin", { state }),
        color: ADMIN_STATE_COLORS[state],
      }),
      /** What the setup needs, for an integration that needs setup. */
      adminReason: (
        integration: Pick<AdminIntegration, "setup_reason" | "message">
      ): string | null => {
        if (integration.setup_reason === null) return null;
        const reason = known(integration.setup_reason);
        return (
          t("adminReason", { reason }) ||
          (reason === "other" ? integration.message : null) ||
          t("adminReason", { reason: "not_set_up" })
        );
      },
      /** The service's own words, for a reason whose copy is generic. */
      serviceMessage: (
        value: Pick<IntegrationAccess, "reason" | "message">
      ): string | null =>
        value.message &&
        value.reason !== null &&
        SERVICE_WORD_REASONS.includes(value.reason)
          ? value.message
          : null,
      /** Why a product of an app is off or has no tools yet. */
      productReason: (reason: IntegrationStateReason | null): string | null =>
        reason === null
          ? null
          : t("adminReason", { reason: known(reason) }) || null,
    };
  }, [t]);
}

export function useIntegrationLabels() {
  const t = useTranslations("admin.integrations");
  return {
    shape: (integration: Pick<AdminIntegration, "shape">) =>
      t(`shape.${integration.shape}`),
    signIn: (
      integration: Pick<AdminIntegration, "auth_mode" | "auth_method">
    ) =>
      t("signInSummary", {
        mode: integration.auth_mode,
        method: integration.auth_method ?? "none",
      }),
  };
}
