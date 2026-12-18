"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  EmptyMessageCard,
  SelectButton,
} from "@opal/components";
import { Section, SettingsLayouts } from "@opal/layouts";
import { SvgOrganization, SvgPlus, SvgUser, SvgUsers } from "@opal/icons";
import useGroups from "@/hooks/useGroups";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useAdminRouteTitle } from "@/lib/adminNavLabels";
import { useModelOptions, useSpendingLimits } from "@/lib/spendingLimits/hooks";
import LimitModal, {
  type LimitModalTarget,
} from "@/views/admin/SpendingLimitsPage/LimitModal";
import {
  GroupCard,
  GroupCardKind,
} from "@/views/admin/SpendingLimitsPage/GroupLimitCards";
import LimitCard from "@/views/admin/SpendingLimitsPage/LimitCard";

const route = ADMIN_ROUTES.SPENDING_LIMITS;

const SECTIONS = [
  { id: "workspace", icon: SvgOrganization },
  { id: "groups", icon: SvgUsers },
  { id: "users", icon: SvgUser },
] as const;
type SectionId = (typeof SECTIONS)[number]["id"];

/** The workspace cards, each on its own tab. */
const WORKSPACE_CARDS = {
  workspace: { path: "workspace/pool", kind: "pool", icon: SvgOrganization },
  users: { path: "workspace/per-user", kind: "perUser", icon: SvgUser },
} as const;

export default function SpendingLimitsPage() {
  const t = useTranslations("admin.spendingLimits");
  const adminRouteTitle = useAdminRouteTitle();
  const { data, error, mutate } = useSpendingLimits();
  const { data: groups = [] } = useGroups(false, false);
  const modelOptions = useModelOptions();
  const [section, setSection] = useState<SectionId>("workspace");
  const [adding, setAdding] = useState<SectionId | null>(null);
  const ready = data !== undefined && !error;

  const header = (
    <SettingsLayouts.Header
      icon={route.icon}
      title={adminRouteTitle(route)}
      description={t("page.description")}
      actions={
        ready
          ? [
              <Dropdown key="add">
                <Dropdown.Trigger asChild>
                  <Button icon={SvgPlus}>{t("card.addLimit")}</Button>
                </Dropdown.Trigger>
                <Dropdown.Data
                  label={t("card.addLimit")}
                  items={SECTIONS.map(({ id, icon }) => {
                    const noGroups = id === "groups" && groups.length === 0;
                    return {
                      kind: "action",
                      id,
                      icon,
                      title: t(`addMenu.${id}.title`),
                      description: t(`addMenu.${id}.description`),
                      disabled: noGroups,
                      tooltip: noGroups
                        ? t("addMenu.groups.noGroups")
                        : undefined,
                      onSelect: () => setAdding(id),
                    };
                  })}
                />
              </Dropdown>,
            ]
          : undefined
      }
    >
      {ready && (
        <Section
          flexDirection="row"
          justifyContent="start"
          height="auto"
          gap={0.5}
          wrap
        >
          {SECTIONS.map(({ id, icon }) => (
            <SelectButton
              key={id}
              icon={icon}
              rounding="full"
              state={section === id ? "selected" : "empty"}
              aria-pressed={section === id}
              onClick={() => setSection(id)}
            >
              {t(`${id}.title`)}
            </SelectButton>
          ))}
        </Section>
      )}
    </SettingsLayouts.Header>
  );

  if (error || !data) {
    return (
      <SettingsLayouts.Root
        width="lg"
        loading={!error}
        error={error ? t("page.loadFailed") : false}
      >
        {header}
        <SettingsLayouts.Body />
      </SettingsLayouts.Root>
    );
  }

  const loaded = data;
  const unpriced = data.unpriced_model_configuration_ids ?? [];
  const refresh = () => void mutate();
  const workspaceCard = (tab: keyof typeof WORKSPACE_CARDS) =>
    tab === "workspace" ? loaded.workspace_pool : loaded.workspace_per_user;

  function addTarget(level: SectionId): LimitModalTarget {
    if (level === "groups") {
      return {
        kind: "group",
        groups: groups.map((g) => ({
          id: g.id,
          name: g.name,
          memberCount: g.member_count,
        })),
        cardsOf: (id) => loaded.groups.find((g) => g.user_group_id === id),
        kinds: Object.values(GroupCardKind),
      };
    }
    const { path, kind, icon } = WORKSPACE_CARDS[level];
    return {
      kind: "card",
      path,
      card: workspaceCard(level),
      description: t(`workspace.${kind}.description`),
      icon,
    };
  }

  function cards(id: SectionId) {
    if (id === "groups") {
      return loaded.groups
        .filter((g) => g.pool.limits.length + g.per_member.limits.length > 0)
        .map((group) => (
          <GroupCard
            key={group.user_group_id}
            groupId={group.user_group_id}
            cards={group}
            title={group.group_name}
            description={t("groups.members", { count: group.member_count })}
            groupName={group.group_name}
            canEditPerMember
            modelOptions={modelOptions}
            unpricedModelIds={unpriced}
            onSaved={refresh}
            data-testid={`spending-limit-card-groups/${group.user_group_id}`}
          />
        ));
    }
    const { path, kind, icon } = WORKSPACE_CARDS[id];
    const card = workspaceCard(id);
    if (card.limits.length === 0) return [];
    return [
      <LimitCard
        key={path}
        title={t(`workspace.${kind}.title`)}
        description={t(`workspace.${kind}.emptyDescription`)}
        icon={icon}
        parts={[
          {
            path,
            card,
            modalDescription: t(`workspace.${kind}.title`),
            showUsage: kind === "pool",
            canEdit: true,
          },
        ]}
        modelOptions={modelOptions}
        unpricedModelIds={unpriced}
        onSaved={refresh}
      />,
    ];
  }

  return (
    <SettingsLayouts.Root width="lg">
      {header}
      <SettingsLayouts.Body paddingTop={2}>
        {SECTIONS.map(({ id, icon }) => {
          const shown = cards(id);
          return (
            <Section
              key={id}
              gap={2}
              alignItems="stretch"
              height="auto"
              className={section === id ? undefined : "hidden"}
            >
              {shown.length > 0 ? (
                shown
              ) : (
                <EmptyMessageCard
                  sizePreset="main-ui"
                  icon={icon}
                  title={t(`${id}.empty`)}
                  description={t(`${id}.emptyDescription`)}
                />
              )}
            </Section>
          );
        })}
      </SettingsLayouts.Body>
      {adding && (
        <LimitModal
          target={addTarget(adding)}
          modelOptions={modelOptions}
          unpricedModelIds={unpriced}
          onClose={() => setAdding(null)}
          onSaved={() => {
            setSection(adding);
            refresh();
          }}
        />
      )}
    </SettingsLayouts.Root>
  );
}
