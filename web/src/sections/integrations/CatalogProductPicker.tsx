"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Card, Collapsible, InputCheckbox } from "@opal/components";
import { CardGrid, Content, InputHorizontal, Section } from "@opal/layouts";
import type { CatalogIntegrationView } from "@/lib/integrations/types";
import { productAllowed } from "@/sections/integrations/CatalogClientFields";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { catalogProductLogo } from "@/sections/integrations/integrationLogo";

/** The keys of the products that a setup adds: each selected product that
 * the sign-in client can serve. */
export function chosenProducts(
  entry: CatalogIntegrationView,
  selected: ReadonlySet<string>,
  ownClient: boolean
): ReadonlySet<string> {
  return new Set(
    entry.products
      .filter(
        (product) =>
          selected.has(product.key) && productAllowed(product, ownClient)
      )
      .map((product) => product.key)
  );
}

interface CatalogProductPickerProps {
  entry: CatalogIntegrationView;
  /** The organization's own client signs in; it serves each product. */
  ownClient: boolean;
  /** The products that the user selected, also ones that the client
   * cannot serve now. */
  selected: ReadonlySet<string>;
  onSelectedChange: (selected: ReadonlySet<string>) => void;
  /** The user's own integration: an admin registers the client that the
   * other products need. */
  own: boolean;
  disabled: boolean;
  /** Under the fold, always shown, such as a Save button. */
  footer?: ReactNode;
}

/** The apps of a catalog entry to add, folded under their count. A product
 * that the sign-in client cannot serve shows why and cannot be selected. */
export default function CatalogProductPicker({
  entry,
  ownClient,
  selected,
  onSelectedChange,
  own,
  disabled,
  footer,
}: CatalogProductPickerProps) {
  const t = useTranslations("admin.integrations.catalog.products");
  const stateCopy = useIntegrationStateCopy();
  const [open, setOpen] = useState(false);
  const chosen = chosenProducts(entry, selected, ownClient);
  const unavailable = own
    ? t("needsAdminClient")
    : (stateCopy.productReason("needs_own_client") ?? undefined);

  return (
    <Card padding={4}>
      <Section gap={4} alignItems="stretch" height="auto">
        <Collapsible.Root open={open} onOpenChange={setOpen}>
          <Collapsible.Header
            name={t("title")}
            foldLabel={t("summary", { count: chosen.size })}
          >
            <Content
              font="main-ui-action"
              title={t("title")}
              description={t("description")}
            />
          </Collapsible.Header>
          <Collapsible.Content paddingTop={4}>
            <CardGrid columnGap={6}>
              {entry.products.map((product) => {
                const allowed = productAllowed(product, ownClient);
                return (
                  <InputHorizontal
                    key={product.key}
                    withLabel
                    center
                    icon={catalogProductLogo(entry, product)}
                    title={product.name}
                    description={allowed ? undefined : unavailable}
                    disabled={!allowed}
                  >
                    <InputCheckbox
                      aria-label={product.name}
                      checked={chosen.has(product.key)}
                      disabled={disabled}
                      onCheckedChange={(checked) => {
                        const next = new Set(selected);
                        if (checked) next.add(product.key);
                        else next.delete(product.key);
                        onSelectedChange(next);
                      }}
                    />
                  </InputHorizontal>
                );
              })}
            </CardGrid>
          </Collapsible.Content>
        </Collapsible.Root>
        {footer}
      </Section>
    </Card>
  );
}
