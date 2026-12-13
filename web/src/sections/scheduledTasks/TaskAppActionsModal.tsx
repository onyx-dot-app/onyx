"use client";

import isEqual from "lodash/isEqual";
import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Modal, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type {
  TaskActionSettings,
  TaskActionView,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import type { EffectivePolicy } from "@/lib/integrations/types";
import { stricterPolicy } from "@/lib/integrations/utils";
import { INHERIT_ALL, taskActionPolicy } from "@/lib/scheduledTasks/utils";
import PolicyToggle from "@/sections/actions/PolicyToggle";
import PluginModalContent from "@/sections/plugins/PluginModalContent";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import { UnsavedChangesModalContent } from "@/sections/modals/UnsavedChangesModal";

const LOOSE_VALUES: readonly EffectivePolicy[] = ["allow", "auto"];

/** A locked action can only be as strict as its integration setting or
 * stricter. */
function canUse(action: TaskActionView, value: EffectivePolicy): boolean {
  return (
    !action.locked || stricterPolicy(action.integration_policy, value) === value
  );
}

function lockedValues(action: TaskActionView): EffectivePolicy[] {
  return LOOSE_VALUES.filter((value) => !canUse(action, value));
}

interface TaskAppActionsModalProps {
  integration: TaskIntegrationView;
  settings: TaskActionSettings;
  onClose: () => void;
  onSave: (settings: TaskActionSettings) => void;
}

export default function TaskAppActionsModal({
  integration,
  settings: initialSettings,
  onClose,
  onSave,
}: TaskAppActionsModalProps) {
  const t = useTranslations("actionPolicies");
  const [settings, setSettings] = useState(initialSettings);
  const isDirty = !isEqual(settings, initialSettings);
  const unsavedChanges = useUnsavedChangesGuard({ isDirty });
  function requestClose() {
    if (unsavedChanges.confirmationOpen) unsavedChanges.cancelLeave();
    else unsavedChanges.requestLeave(onClose);
  }
  function handleDismiss(event: Event) {
    const alreadyPrevented = event.defaultPrevented;
    event.preventDefault();
    if (!alreadyPrevented) requestClose();
  }

  // An unavailable action is hidden; its setting stays. An admin Blocked is
  // final, so those actions have no choice to show.
  const listed = integration.actions.filter((action) => action.available);
  const runnable = listed.filter(
    (action) => action.integration_policy !== "blocked"
  );
  const adminBlocked = listed.length - runnable.length;
  const currents = new Set(
    runnable.map((action) => taskActionPolicy(settings, action))
  );
  const overall = currents.size === 1 ? ([...currents][0] ?? null) : null;
  const reads = runnable.filter((action) => action.read_only === true);
  const groups =
    reads.length > 0 && reads.length < runnable.length
      ? ([
          { id: "read", actions: reads },
          {
            id: "write",
            actions: runnable.filter((action) => !reads.includes(action)),
          },
        ] as const)
      : ([{ id: "other", actions: runnable }] as const);
  const customized = !isEqual(settings, INHERIT_ALL);

  function choose(actions: readonly TaskActionView[], value: EffectivePolicy) {
    setSettings((current) => ({
      ...current,
      actions: {
        ...current.actions,
        ...Object.fromEntries(
          actions
            .filter((action) => canUse(action, value))
            // A locked Allow or Auto that equals the integration setting
            // runs as it, so it inherits. A stricter value, such as Auto
            // under an integration Allow, stays.
            .map((action) => [
              action.id,
              action.locked &&
              LOOSE_VALUES.includes(value) &&
              value === action.integration_policy
                ? "inherit"
                : value,
            ])
        ),
      },
    }));
  }

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) requestClose();
      }}
    >
      <PluginModalContent
        onInteractOutside={handleDismiss}
        onEscapeKeyDown={handleDismiss}
      >
        {unsavedChanges.confirmationOpen ? (
          <UnsavedChangesModalContent
            onCancel={unsavedChanges.cancelLeave}
            onDiscard={unsavedChanges.discardAndLeave}
          />
        ) : null}
        <div
          hidden={unsavedChanges.confirmationOpen}
          className={unsavedChanges.confirmationOpen ? "hidden" : "contents"}
        >
          <Modal.Header
            title={t("appTitle", { name: integration.name })}
            description={t("taskModalDescription")}
            onClose={requestClose}
          />
          <Modal.Body>
            <Section height="auto" alignItems="stretch" gap={3}>
              {runnable.length === 0 ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("emptyActions")}
                </Text>
              ) : (
                // Inset like the rows of the card, so the toggles line up.
                <div className="pe-[calc(0.5rem+1px)]">
                  <Section
                    flexDirection="row"
                    justifyContent="end"
                    alignItems="center"
                    height="auto"
                    gap={2}
                  >
                    <Text font="secondary-body" color="text-03">
                      {t("setAll")}
                    </Text>
                    <PolicyToggle
                      label={t("setAll")}
                      value={overall}
                      disabledValues={LOOSE_VALUES.filter(
                        (value) =>
                          !runnable.some((action) => canUse(action, value))
                      )}
                      onChange={(value) => choose(runnable, value)}
                    />
                  </Section>
                </div>
              )}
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
                        padding={0}
                        rounding={4}
                        border="solid"
                        color="background-tint-01"
                      >
                        {group.actions.map((action) => (
                          <ActionRow
                            key={action.id}
                            action={action}
                            value={taskActionPolicy(settings, action)}
                            onChange={(value) => choose([action], value)}
                          />
                        ))}
                      </Card>
                    </Section>
                  )
              )}
              {adminBlocked > 0 && (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("adminBlocked", { count: adminBlocked })}
                </Text>
              )}
            </Section>
          </Modal.Body>
          <Modal.Footer>
            <Button
              prominence="tertiary"
              disabled={!customized}
              onClick={() => setSettings(INHERIT_ALL)}
            >
              {t("resetDefaults")}
            </Button>
            <Button prominence="secondary" onClick={requestClose}>
              {t("cancel")}
            </Button>
            <Button disabled={!isDirty} onClick={() => onSave(settings)}>
              {t("saveChanges")}
            </Button>
          </Modal.Footer>
        </div>
      </PluginModalContent>
    </Modal>
  );
}

interface ActionRowProps {
  action: TaskActionView;
  value: EffectivePolicy;
  onChange: (value: EffectivePolicy) => void;
}

function ActionRow({ action, value, onChange }: ActionRowProps) {
  const t = useTranslations("actionPolicies");
  const locked = lockedValues(action);
  const tooltip = locked.includes("allow")
    ? t(locked.includes("auto") ? "lockedAuto" : "lockedAllow")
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
          as="p"
          font="main-ui-body"
          color="text-04"
          wordWrap="wrap-anywhere"
          tooltip={tooltip}
        >
          {action.display_name}
        </Text>
      </Section>
      <PolicyToggle
        label={t("actionSetting", { action: action.display_name })}
        value={value}
        disabledValues={locked}
        onChange={onChange}
      />
    </Section>
  );
}
