"use client";

import { useTranslations } from "next-intl";
import {
  InputSingleSelect,
  SelectCard,
  Table,
  type SelectOption,
  type TableColumn,
} from "@opal/components";
import { useScreenSize } from "@opal/hooks";
import SvgCheck from "@opal/icons/check";
import {
  Content,
  ContentAction,
  InputHorizontal,
  Section,
} from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/**
 * The access column's fixed width. Wide enough for the longest label
 * ("Ansehen & Chatten") with its icon and chevron; narrower on a phone, so
 * the name keeps some room.
 */
function useAccessColumnWidth(): number {
  const { isMobile } = useScreenSize();
  return isMobile ? 140 : 200;
}

/** One row of the people table: an owner, a share, or a fixed group. */
export interface ShareAccessTableRow {
  id: string;
  name: string | RichStr;
  description?: string | RichStr;
  icon: IconFunctionComponent;
  /** The access cell: a `SharePermissionMenu` with `layout="row"`, or a
   * `RowAction`. */
  trailing: React.ReactNode;
}

export interface ShareAccessTableProps {
  label: string;
  rows: ShareAccessTableRow[];
}

export function ShareAccessTable({ label, rows }: ShareAccessTableProps) {
  const accessColumnWidth = useAccessColumnWidth();
  if (rows.length === 0) return null;

  const columns: TableColumn<ShareAccessTableRow>[] = [
    {
      kind: "qualifier",
      content: "icon",
      icon: (row) => row.icon,
      background: true,
    },
    {
      kind: "data",
      field: "name",
      title: label,
      weight: 60,
      minWidth: 80,
      // Long names cut, so the access column stays in view on a phone.
      truncate: true,
      sortable: false,
      hideable: false,
      cell: (name, row) => (
        <Content
          font="main-ui-action"
          title={name}
          titleMaxLines={1}
          description={row.description}
          descriptionMaxLines={1}
        />
      ),
    },
    {
      kind: "display",
      id: "access",
      // Fixed, so every row's access cell starts at the same x.
      width: { fixed: accessColumnWidth },
      hideable: false,
      cell: (row) => row.trailing,
    },
  ];

  return (
    <Table
      label={label}
      items={rows}
      columns={columns}
      getRowId={(row) => row.id}
      pageSize={false}
      prominence="secondary"
      header={false}
    />
  );
}

export interface ShareScopeOption<T extends string> {
  value: T;
  title: string;
  description: string | RichStr;
  icon: IconFunctionComponent;
  /** Why the card cannot be picked now. It shows in place of the
   * description. */
  disabledReason?: string;
}

export interface ShareScopeCardsProps<T extends string> {
  /** The accessible name of the group of cards. */
  label: string;
  value: T;
  options: ShareScopeOption<T>[];
  /** Left out, the cards are read-only. */
  onChange?: (value: T) => void;
  disabled?: boolean;
}

/**
 * Who can use the item: one card per scope, as in the Share Chat dialog. The
 * picked card is filled and checked.
 */
export function ShareScopeCards<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled = false,
}: ShareScopeCardsProps<T>) {
  const t = useTranslations("chat.modals.share");
  const pickable =
    disabled || !onChange
      ? []
      : options.filter((option) => !option.disabledReason);

  function moveWithArrows(event: React.KeyboardEvent<HTMLElement>) {
    const step =
      event.key === "ArrowRight" || event.key === "ArrowDown"
        ? 1
        : event.key === "ArrowLeft" || event.key === "ArrowUp"
          ? -1
          : 0;
    if (step === 0 || pickable.length === 0) return;
    event.preventDefault();
    const index = pickable.findIndex((option) => option.value === value);
    const next = pickable[(index + step + pickable.length) % pickable.length];
    if (!next || next.value === value) return;
    onChange?.(next.value);
    const group = event.currentTarget;
    requestAnimationFrame(() =>
      group
        .querySelector<HTMLElement>('[role="radio"][aria-checked="true"]')
        ?.focus()
    );
  }

  return (
    <Section gap={1} height="auto" alignItems="stretch">
      <Content font="main-ui-action" title={t("generalAccess.title")} />
      <Section
        role="radiogroup"
        aria-label={label}
        onKeyDown={moveWithArrows}
        flexDirection="row"
        alignItems="stretch"
        gap={2}
        height="auto"
        wrap
      >
        {options.map((option) => {
          const selected = option.value === value;
          const locked =
            disabled || !onChange || (!!option.disabledReason && !selected);
          return (
            <Section
              key={option.value}
              grow={1}
              basis={14}
              height="auto"
              alignItems="stretch"
            >
              <SelectCard
                role="radio"
                aria-checked={selected}
                aria-label={option.title}
                state={selected ? "filled" : "empty"}
                disabled={locked && !selected}
                padding={1}
                rounding={2}
                height="full"
                // One tab stop, on the picked card; the arrows move the pick.
                tabIndex={selected ? 0 : -1}
                // The picked card keeps a no-op click so it stays focusable,
                // and picking it again changes nothing.
                onClick={
                  locked && !selected
                    ? undefined
                    : () => {
                        if (!selected) onChange?.(option.value);
                      }
                }
              >
                <ContentAction
                  font="main-ui-action"
                  icon={option.icon}
                  title={option.title}
                  description={option.disabledReason ?? option.description}
                  padding={0}
                  color="interactive"
                  rightChildren={
                    selected ? (
                      <SvgCheck
                        size={16}
                        className="shrink-0 stroke-action-selection-05"
                      />
                    ) : undefined
                  }
                />
              </SelectCard>
            </Section>
          );
        })}
      </Section>
    </Section>
  );
}

export interface ShareLevelFieldProps {
  title: string;
  description?: string;
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void;
  disabled?: boolean;
  /** The option that means "no setting of its own". */
  defaultOption?: string;
}

/** The level for everyone the scope reaches, such as the install setting,
 * as a labelled field under the scope cards. */
export function ShareLevelField({
  title,
  description,
  value,
  options,
  onChange,
  disabled = false,
  defaultOption,
}: ShareLevelFieldProps) {
  return (
    <InputHorizontal
      title={title}
      description={description}
      responsive
      fillInput
      center
    >
      <InputSingleSelect
        placeholder={title}
        value={value}
        defaultOption={defaultOption}
        options={options}
        disabled={disabled}
        onValueChange={onChange}
      />
    </InputHorizontal>
  );
}
