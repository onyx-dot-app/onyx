"use client";

import { Fragment, type ReactNode } from "react";
import { Section } from "@opal/layouts";
import { Text } from "@opal/components";
import { type LinkProps, NavLink } from "@opal/navigation";
import type { RichStr } from "@opal/types";

export interface TitleCrumb {
  key: string;
  label: string | RichStr;
  /** Shown before the label of a crumb that does not truncate. */
  icon?: ReactNode;
  /** Where the crumb leads; the last crumb, the page itself, has none. */
  link?: Pick<LinkProps, "href"> & Partial<Pick<LinkProps, "onClick">>;
  /** Cut with a tooltip when the row is short; else kept whole. */
  truncate: boolean;
  /** Shows in place of the label, for a crumb that opens a menu. */
  control?: ReactNode;
}

interface TitleCrumbsProps {
  crumbs: TitleCrumb[];
  /** Sits right after the last crumb, which then takes only its own width. */
  trailing?: ReactNode;
}

/** The page header's title: crumbs with a slash between them. */
export default function TitleCrumbs({ crumbs, trailing }: TitleCrumbsProps) {
  return (
    <Section flexDirection="row" justifyContent="start" gap={0.5} height="fit">
      {crumbs.map((crumb, index) => {
        const last = index === crumbs.length - 1;
        const fills = last && trailing === undefined;
        const text = (
          <Text
            as="p"
            font="main-ui-action"
            color={last ? "text-04" : "text-03"}
            {...(crumb.truncate
              ? { maxLines: 1, overflowTooltip: true }
              : { wordWrap: "whitespace-nowrap" })}
          >
            {crumb.label}
          </Text>
        );
        return (
          <Fragment key={crumb.key}>
            {index > 0 && (
              <Text font="main-ui-action" color="text-03">
                /
              </Text>
            )}
            {crumb.control !== undefined ? (
              // A control keeps its own width, so a long label would push
              // the row into the header's actions; it shrinks and clips.
              <Section
                width="auto"
                height="fit"
                shrink
                minWidth={0}
                className="overflow-hidden"
              >
                {crumb.control}
              </Section>
            ) : crumb.truncate ? (
              <Section
                alignItems="stretch"
                height="fit"
                grow={fills ? 1 : 0}
                // Each crumb starts at its own text's width, so the crumbs
                // shrink only when the row is too narrow for them all. A
                // full-width last crumb would overflow the row by itself and
                // cut the crumbs before it, even with room to spare.
                width="auto"
                shrink
              >
                {crumb.link ? (
                  <NavLink
                    {...crumb.link}
                    shallow={crumb.key === "chat"}
                    prefetch={false}
                    className="min-w-0 hover:underline"
                  >
                    {text}
                  </NavLink>
                ) : (
                  text
                )}
              </Section>
            ) : (
              <Section flexDirection="row" gap={0.25} width="fit" height="fit">
                {crumb.icon}
                {text}
              </Section>
            )}
          </Fragment>
        );
      })}
      {trailing}
    </Section>
  );
}
