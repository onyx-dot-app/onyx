"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard, Text, type TableColumn } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useScreenSize } from "@opal/hooks";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useMemberActionPolicies } from "@/lib/integrations/hooks";
import { saveMemberActionPolicies } from "@/lib/integrations/svc";
import type {
  MemberAction,
  EffectivePolicy,
  PolicyValue,
} from "@/lib/integrations/types";
import { stricterPolicy } from "@/lib/integrations/utils";
import PolicyToggle, {
  usePolicyOptions,
} from "@/sections/actions/PolicyToggle";
import IntegrationActionsTable, {
  type ActionRow,
} from "@/sections/integrations/IntegrationActionsTable";
import { fetchErrorDetail } from "@/lib/fetcher";

function currentPolicy(action: MemberAction): EffectivePolicy {
  return action.user_policy ?? action.effective_admin_policy;
}

interface MemberActionsTabProps {
  integrationId: number;
}

/** The actions of an integration for the user: the admin's setting of each
 * action, read-only, and the user's own setting beside it. */
export default function MemberActionsTab({
  integrationId,
}: MemberActionsTabProps) {
  const t = useTranslations("plugins.member.alwaysAllow");
  const { data, error, isLoading, mutate } =
    useMemberActionPolicies(integrationId);
  // On a phone, the names of the choices leave no room for the action names.
  const { isMobile } = useScreenSize();
  const policyOptions = usePolicyOptions();

  if (isLoading) return <IconLoader />;
  if (error || !data)
    return (
      <Section alignItems="start" gap={2} height="auto">
        <MessageCard variant="error" title={t("loadFailed")} />
        <Button prominence="secondary" onClick={() => void mutate()}>
          {t("retry.label")}
        </Button>
      </Section>
    );
  // An unavailable action is hidden; its saved setting stays.
  const actions = data.actions.filter((action) => action.available);
  if (actions.length === 0) return null;
  const readOnly = isFixtureId(integrationId);
  const loaded = data;
  const canSave = data.users_can_save_always_allow;

  // Allow in place of a stricter admin value needs the admin's permission. A
  // saved value stays selectable after the admin stops new grants, so the
  // user can still move off it and back.
  function canPick(action: MemberAction, value: EffectivePolicy): boolean {
    if (value !== "allow") return true;
    return (
      !action.always_asks &&
      (canSave ||
        stricterPolicy(action.effective_admin_policy, value) === value ||
        currentPolicy(action) === value)
    );
  }

  function lockedValues(actions: MemberAction[]): PolicyValue[] {
    return (["allow"] as const).filter(
      (value) => !actions.some((action) => canPick(action, value))
    );
  }

  // A choice shows at once, over the choices still saving, and goes back if
  // its save fails; the other rows stay usable while it saves.
  async function save(choices: Record<number, PolicyValue>) {
    try {
      await mutate(saveMemberActionPolicies(integrationId, choices), {
        optimisticData: (_committed, shown = loaded) => ({
          ...shown,
          actions: shown.actions.map((action) =>
            action.id in choices
              ? { ...action, user_policy: choices[action.id] ?? null }
              : action
          ),
        }),
        rollbackOnError: true,
        revalidate: false,
      });
    } catch (saveError) {
      // The rollback drops the earlier saves still waiting for a reply, so
      // reload what the server saved.
      void mutate();
      toast.error(fetchErrorDetail(saveError) ?? t("saveFailed"));
    }
  }

  const isRunnable = (action: MemberAction) =>
    action.effective_admin_policy !== "blocked";
  const adminBlocked = actions.filter((action) => !isRunnable(action)).length;

  const columns: TableColumn<ActionRow<MemberAction>>[] = [
    {
      kind: "display",
      id: "admin",
      title: t("columns.admin"),
      width: { weight: 15, minWidth: 112 },
      alignment: "center",
      cell: (row) => (
        <Text font="secondary-body" color="text-04">
          {policyOptions.find(
            (option) => option.value === row.action.effective_admin_policy
          )?.label ?? ""}
        </Text>
      ),
    },
    {
      kind: "display",
      id: "yours",
      title: t("columns.yours"),
      width: { weight: 25, minWidth: isMobile ? 120 : 280 },
      alignment: "right",
      cell: (row) =>
        row.action.effective_admin_policy !== "blocked" && (
          <PolicyToggle
            disabled={readOnly}
            label={t("choice", { name: row.name })}
            showLabels={!isMobile}
            value={currentPolicy(row.action)}
            disabledValues={lockedValues([row.action])}
            onChange={(value) => {
              if (value !== row.action.user_policy)
                void save({ [row.action.id]: value });
            }}
          />
        ),
    },
  ];

  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <IntegrationActionsTable
        actions={actions}
        columns={columns}
        headerActions={(shown) => {
          // Set all acts on the rows that the filter and the search show.
          const runnable = shown.filter(isRunnable);
          if (runnable.length === 0) return null;
          const currents = new Set(runnable.map(currentPolicy));
          return (
            <Section
              flexDirection="row"
              alignItems="center"
              width="auto"
              height="auto"
              gap={2}
            >
              <Text font="secondary-body" color="text-03">
                {t("setAll.label")}
              </Text>
              <PolicyToggle
                disabled={readOnly}
                label={t("setAll.label")}
                value={currents.size === 1 ? ([...currents][0] ?? null) : null}
                disabledValues={lockedValues(runnable)}
                onChange={(value) =>
                  void save(
                    Object.fromEntries(
                      runnable
                        // Rewriting a saved Allow fails once the admin stops
                        // new grants; an Ask that only follows the admin is
                        // still saved as the user's.
                        .filter(
                          (action) =>
                            canPick(action, value) &&
                            action.user_policy !== value
                        )
                        .map((action) => [action.id, value])
                    )
                  )
                }
              />
            </Section>
          );
        }}
      />
      {adminBlocked > 0 && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("blocked", { count: adminBlocked })}
        </Text>
      )}
    </Section>
  );
}
