"use client";

import { useId, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, EmptyMessageCard, Tabs } from "@opal/components";
import { useScreenSize } from "@opal/hooks";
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
] as const;
type SectionId = (typeof SECTIONS)[number]["id"];

/** The workspace tab's cards: the shared budget and the per-user default. */
const WORKSPACE_CARDS = {
  pool: { path: "workspace/pool", icon: SvgOrganization },
  perUser: { path: "workspace/per-user", icon: SvgUser },
} as const;
type WorkspaceKind = keyof typeof WORKSPACE_CARDS;

const ADD_OPTIONS = [
  { id: "pool", icon: SvgOrganization },
  { id: "perUser", icon: SvgUser },
  { id: "groups", icon: SvgUsers },
] as const;
type AddId = (typeof ADD_OPTIONS)[number]["id"];

export default function SpendingLimitsPage() {
  const t = useTranslations("admin.spendingLimits");
  const adminRouteTitle = useAdminRouteTitle();
  const { data, error, mutate } = useSpendingLimits();
  const { isMobile } = useScreenSize();
  const { data: groups = [] } = useGroups(false, false);
  const modelOptions = useModelOptions();
  const [section, setSection] = useState<SectionId>("workspace");
  const tabsId = useId();
  const [adding, setAdding] = useState<AddId | null>(null);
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
                  items={ADD_OPTIONS.map(({ id, icon }) => {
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
        <Tabs
          variant="contained"
          value={section}
          onValueChange={(value) => setSection(value as SectionId)}
        >
          <Tabs.List>
            {SECTIONS.map(({ id, icon }) => (
              <Tabs.Trigger
                key={id}
                value={id}
                icon={icon}
                // The panels live in the page body, outside this Tabs root.
                id={`${tabsId}-tab-${id}`}
                aria-controls={`${tabsId}-panel-${id}`}
              >
                {t(isMobile ? `${id}.shortTitle` : `${id}.title`)}
              </Tabs.Trigger>
            ))}
          </Tabs.List>
        </Tabs>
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
  const workspaceCard = (kind: WorkspaceKind) =>
    kind === "pool" ? loaded.workspace_pool : loaded.workspace_per_user;

  function addTarget(level: AddId): LimitModalTarget {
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
    const { path, icon } = WORKSPACE_CARDS[level];
    return {
      kind: "card",
      path,
      card: workspaceCard(level),
      description: t(`workspace.${level}.description`),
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
    return (Object.keys(WORKSPACE_CARDS) as WorkspaceKind[])
      .filter((kind) => workspaceCard(kind).limits.length > 0)
      .map((kind) => {
        const { path, icon } = WORKSPACE_CARDS[kind];
        return (
          <LimitCard
            key={path}
            title={t(`workspace.${kind}.title`)}
            description={t(`workspace.${kind}.emptyDescription`)}
            icon={icon}
            parts={[
              {
                path,
                card: workspaceCard(kind),
                modalDescription: t(`workspace.${kind}.title`),
                showUsage: kind === "pool",
                canEdit: true,
              },
            ]}
            modelOptions={modelOptions}
            unpricedModelIds={unpriced}
            onSaved={refresh}
          />
        );
      });
  }

  return (
    <SettingsLayouts.Root width="lg">
      {header}
      <SettingsLayouts.Body paddingTop={2}>
        {SECTIONS.map(({ id, icon }) => {
          const shown = cards(id);
          return (
            <div
              key={id}
              role="tabpanel"
              id={`${tabsId}-panel-${id}`}
              aria-labelledby={`${tabsId}-tab-${id}`}
              hidden={section !== id}
            >
              <Section gap={2} alignItems="stretch" height="auto">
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
            </div>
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
            setSection(adding === "groups" ? "groups" : "workspace");
            refresh();
          }}
        />
      )}
    </SettingsLayouts.Root>
  );
}
