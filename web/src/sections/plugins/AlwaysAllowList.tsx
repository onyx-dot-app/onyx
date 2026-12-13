"use client";

import { useTranslations } from "next-intl";
import { Button, Card, MessageCard, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useMemberActionPolicies } from "@/lib/integrations/hooks";
import { saveMemberActionPolicies } from "@/lib/integrations/svc";
import type { MemberAction, EffectivePolicy } from "@/lib/integrations/types";
import { stricterPolicy } from "@/lib/integrations/utils";
import PolicyToggle from "@/sections/actions/PolicyToggle";
import { PanelSection } from "@/sections/customize/CustomizePanel";
import { fetchErrorDetail } from "@/lib/fetcher";

function currentPolicy(action: MemberAction): EffectivePolicy {
  return action.user_policy ?? action.effective_admin_policy;
}

interface AlwaysAllowListProps {
  integrationId: number;
}

export default function AlwaysAllowList({
  integrationId,
}: AlwaysAllowListProps) {
  const t = useTranslations("plugins.member.alwaysAllow");
  const { data, error, isLoading, mutate } =
    useMemberActionPolicies(integrationId);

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
  const loaded = data;
  const canSave = data.users_can_save_always_allow;

  // Allow and Auto in place of a stricter admin value need the admin's
  // permission. A saved value stays selectable after the admin stops new
  // grants, so the user can still move off it and back.
  function canPick(action: MemberAction, value: EffectivePolicy): boolean {
    if (value !== "allow" && value !== "auto") return true;
    return (
      !action.always_asks &&
      (canSave ||
        stricterPolicy(action.effective_admin_policy, value) === value ||
        currentPolicy(action) === value)
    );
  }

  function lockedValues(actions: MemberAction[]): EffectivePolicy[] {
    return (["allow", "auto"] as const).filter(
      (value) => !actions.some((action) => canPick(action, value))
    );
  }

  // A choice shows at once, over the choices still saving, and goes back if
  // its save fails; the other rows stay usable while it saves.
  async function save(choices: Record<number, EffectivePolicy>) {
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

  const runnable = actions.filter(
    (action) => action.effective_admin_policy !== "blocked"
  );
  const adminBlocked = actions.length - runnable.length;
  const currents = new Set(runnable.map(currentPolicy));
  const overall = currents.size === 1 ? ([...currents][0] ?? null) : null;
  const reads = runnable.filter((action) => action.read_only === true);
  const groups =
    reads.length > 0 && reads.length < runnable.length
      ? ([
          { id: "read", actions: reads },
          { id: "write", actions: runnable.filter((a) => !reads.includes(a)) },
        ] as const)
      : ([{ id: "other", actions: runnable }] as const);

  function setAll(value: EffectivePolicy) {
    void save(
      Object.fromEntries(
        runnable
          // Rewriting a saved Allow fails once the admin stops new grants;
          // an Ask that only follows the admin is still saved as the user's.
          .filter(
            (action) => canPick(action, value) && action.user_policy !== value
          )
          .map((action) => [action.id, value])
      )
    );
  }

  return (
    <PanelSection
      title={t("title")}
      action={
        runnable.length > 0 && (
          // Inset like the rows of the card, so its edge lines up with theirs.
          <div className="pe-[calc(1rem+1px)]">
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
                label={t("setAll.label")}
                value={overall}
                disabledValues={lockedValues(runnable)}
                onChange={setAll}
              />
            </Section>
          </div>
        )
      }
    >
      <Section gap={3} alignItems="stretch" height="auto">
        {groups.map(
          (group) =>
            group.actions.length > 0 && (
              <Section
                key={group.id}
                gap={1}
                alignItems="stretch"
                height="auto"
              >
                {group.id !== "other" && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t(`groups.${group.id}`)}
                  </Text>
                )}
                <Card
                  padding={2}
                  rounding={4}
                  border="solid"
                  color="background-tint-01"
                >
                  {group.actions.map((action) => (
                    <ActionRow
                      key={action.id}
                      action={action}
                      disabledValues={lockedValues([action])}
                      onChange={(value) => {
                        if (value !== action.user_policy)
                          void save({ [action.id]: value });
                      }}
                    />
                  ))}
                </Card>
              </Section>
            )
        )}
        {adminBlocked > 0 && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("blocked", { count: adminBlocked })}
          </Text>
        )}
      </Section>
    </PanelSection>
  );
}

interface ActionRowProps {
  action: MemberAction;
  disabledValues: EffectivePolicy[];
  onChange: (value: EffectivePolicy) => void;
}

function ActionRow({ action, disabledValues, onChange }: ActionRowProps) {
  const t = useTranslations("plugins.member.alwaysAllow");
  const tooltip = action.always_asks
    ? t("alwaysAsks")
    : action.description && action.description !== action.display_name
      ? action.description
      : undefined;

  return (
    <Section
      flexDirection="row"
      justifyContent="between"
      alignItems="center"
      height="auto"
      gap={2}
      padding={2}
    >
      <Section alignItems="start" height="auto" grow={1} basis={0}>
        <Text
          font="main-ui-body"
          color="text-04"
          maxLines={1}
          tooltip={tooltip}
        >
          {action.display_name}
        </Text>
      </Section>
      <PolicyToggle
        label={t("choice", { name: action.display_name })}
        value={currentPolicy(action)}
        disabledValues={disabledValues}
        onChange={onChange}
      />
    </Section>
  );
}
