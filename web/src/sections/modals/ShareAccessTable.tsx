"use client";

import { Card, IconContainer, Table, Text } from "@opal/components";
import { useScreenSize } from "@opal/hooks";
import type { TableColumn } from "@opal/components";
import { Content, Section } from "@opal/layouts";
import type { IconFunctionComponent, RichStr } from "@opal/types";

/** px per rem, to turn a px width into `Section`'s rem width. */
const PX_PER_REM = 16;

/** The Opal table cell's horizontal padding, per side (`px-1`). */
const TABLE_CELL_PADDING_PX = 4;

/**
 * The access column's fixed width, shared by the general-access row and the
 * people table. Wide enough for the longest label ("Ansehen & Chatten") with
 * its icon and chevron; narrower on a phone, so the name keeps some room.
 */
function useAccessColumnWidth(): number {
  const { isMobile } = useScreenSize();
  return isMobile ? 140 : 200;
}

/** General-access row padding, a spacing step: 4px, the people rows' inset. */
const SCOPE_ROW_PADDING = 1;

/**
 * Padding around the scope icon, a spacing step: 8px around its 20px box
 * makes a 36px slot, a RowAction's height, so the glyph sits where the
 * people rows' icons do.
 */
const SCOPE_ICON_PADDING = 2;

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

export interface ShareScopeRowProps {
  icon: IconFunctionComponent;
  /** The scope menu (`SharePermissionMenu` with `layout="row"`). */
  scopeMenu: React.ReactNode;
  /** The organization's access level. Left out while only invited people
   * have access, since no level applies then. */
  accessMenu?: React.ReactNode;
  /** What the scope means, under the scope menu. */
  description?: string | RichStr;
}

/**
 * The general-access row. It mirrors a people row, so its icon, scope label
 * and access menu line up with the table below it.
 */
export function ShareScopeRow({
  icon,
  scopeMenu,
  accessMenu,
  description,
}: ShareScopeRowProps) {
  const { isMobile } = useScreenSize();
  // The access menu's width: the column less its cell padding.
  const accessMenuWidth = useAccessColumnWidth() - 2 * TABLE_CELL_PADDING_PX;
  return (
    <Card padding={SCOPE_ROW_PADDING} color="background-tint-01">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="start"
        gap={0}
        height="auto"
      >
        <Section width="fit" height="auto" padding={SCOPE_ICON_PADDING}>
          <IconContainer icon={icon} />
        </Section>
        <Section
          height="auto"
          alignItems="stretch"
          gap={0}
          className="min-w-0 flex-1"
        >
          {scopeMenu}
          {description && (
            // The menu's own inset, so the text starts under its label.
            <Section height="auto" padding={[0, 2, 2, 2]} alignItems="start">
              <Text as="p" font="secondary-body" color="text-03">
                {description}
              </Text>
            </Section>
          )}
          {/* A phone has no room beside the scope: the menu goes below. */}
          {isMobile && accessMenu}
        </Section>
        {!isMobile && accessMenu && (
          <Section
            width={accessMenuWidth / PX_PER_REM}
            height="auto"
            // ms-1 keeps the two menus apart; the right edge stays put
            className="ms-1 shrink-0"
          >
            {accessMenu}
          </Section>
        )}
      </Section>
    </Card>
  );
}
