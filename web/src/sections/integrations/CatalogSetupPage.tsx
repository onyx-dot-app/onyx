"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  Collapsible,
  InputCheckbox,
  InputSingleSelect,
  InputTypeIn,
  Text,
} from "@opal/components";
import {
  Content,
  InputHorizontal,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import {
  useIntegrationCatalog,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import { createIntegration } from "@/lib/integrations/svc";
import type {
  CatalogEntry,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogClientFields, {
  ownClientRequired,
  productAllowed,
} from "@/sections/integrations/CatalogClientFields";
import {
  AVAILABILITIES,
  useIntegrationPolicyOptions,
} from "@/sections/integrations/IntegrationAccessSetting";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import { DEFAULT_SIGN_IN, signInPayload } from "@/sections/integrations/signIn";

interface CatalogSetupPageProps {
  catalogKey: string;
}

/** The admin setup page of a catalog entry. Each visit sets up a new
 * integration from the entry, also when the organization has one already. */
export default function CatalogSetupPage({
  catalogKey,
}: CatalogSetupPageProps) {
  const t = useTranslations("admin.integrations.catalog");
  const listCrumb = useListCrumb("integrations");
  const { data, error, isLoading } = useIntegrationCatalog();
  const entry = data?.find((candidate) => candidate.key === catalogKey);
  if (entry?.can_set_up) return <CatalogSetupForm entry={entry} />;
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("title", { name: entry?.name ?? catalogKey })}
      loading={isLoading}
      error={error ? t("loadFailed") : entry ? t("cannotSetUp") : false}
      notFound={data && !entry && t("notFound")}
    />
  );
}

interface CatalogSetupFormProps {
  entry: CatalogEntry;
}

/** The name, the products, the vendor console steps, the OAuth client and the access
 * of one entry. On a deployment with Onyx's own client, the client is under
 * Advanced; without it, an entry that needs a client asks for one. */
function CatalogSetupForm({ entry }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const nameCopy = useTranslations("admin.integrations.add.name");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const accessOptions = useIntegrationPolicyOptions();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const [name, setName] = useState(entry.name);
  const [ownClient, setOwnClient] = useState(() => ownClientRequired(entry));
  const [client, setClient] = useState<Record<string, string>>({});
  const [enabled, setEnabled] = useState<Record<string, boolean>>(() =>
    Object.fromEntries(
      entry.products.map((product) => [
        product.key,
        product.default_on && product.allowed,
      ])
    )
  );
  // Server URLs that the admin changed, by product.
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [access, setAccess] = useState<IntegrationAvailability>("available");
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);

  const clientId = client.client_id?.trim() ?? "";
  const missingClient = ownClient && !clientId;
  const noProduct = !entry.products.some(
    (product) => enabled[product.key] && productAllowed(product, ownClient)
  );

  async function submit() {
    setShowErrors(true);
    if (!name.trim() || missingClient || noProduct) return;
    setBusy(true);
    try {
      const signIn = signInPayload({
        ...DEFAULT_SIGN_IN,
        authMode: "individual",
        authMethod: "oauth2",
        providerMode: "discovery",
        clientId,
        clientSecret: client.client_secret ?? "",
      });
      const created = await createIntegration({
        // A scoped manager's integration starts Off, given to the manager.
        state: isGlobalHolder ? access : undefined,
        name: name.trim(),
        description: entry.description,
        ...signIn,
        // No client: Onyx's own client, or a client that the sign-in
        // registers.
        oauth_client: ownClient ? signIn.oauth_client : null,
        config: {
          shape: "mcp_server",
          catalog_key: entry.key,
          products: entry.products.map((product) => ({
            key: product.key,
            enabled:
              !!enabled[product.key] && productAllowed(product, ownClient),
            url: urls[product.key]?.trim() || undefined,
          })),
        },
      });
      toast.success(t("created", { name: created.name }));
      navigation.go(
        integrationDetailHref(
          created.id,
          created.setup_reason !== null ? "configuration" : "actions"
        )
      );
      await refreshIntegrationLists();
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? error.message
          : t("createFailed", { name: name.trim() || entry.name })
      );
      setBusy(false);
    }
  }

  const clientFields = (
    <CatalogClientFields
      entry={entry}
      ownClient={ownClient}
      onOwnClientChange={setOwnClient}
      values={client}
      onChange={setClient}
      disabled={busy}
      missingClientId={showErrors && missingClient}
    />
  );

  const body = (
    <>
      <Card padding={4}>
        <InputVertical
          title={nameCopy("title")}
          error={showErrors && !name.trim() ? nameCopy("required") : undefined}
        >
          <InputTypeIn
            aria-label={nameCopy("title")}
            placeholder={nameCopy("placeholder")}
            value={name}
            variant={busy ? "disabled" : "primary"}
            onChange={(event) => setName(event.target.value)}
          />
        </InputVertical>
      </Card>
      {entry.products.length > 1 && (
        <Card padding={4}>
          <Section gap={3} alignItems="stretch" height="auto">
            <Content
              font="main-ui-action"
              title={t("products.title")}
              description={t("products.description")}
            />
            {entry.products.map((product) => (
              <InputHorizontal
                key={product.key}
                withLabel
                center
                title={product.name}
                description={
                  productAllowed(product, ownClient)
                    ? undefined
                    : (stateCopy.productReason(product.reason) ?? undefined)
                }
                disabled={busy || !productAllowed(product, ownClient)}
              >
                <InputCheckbox
                  aria-label={product.name}
                  checked={
                    !!enabled[product.key] && productAllowed(product, ownClient)
                  }
                  onCheckedChange={(checked) =>
                    setEnabled((current) => ({
                      ...current,
                      [product.key]: checked,
                    }))
                  }
                />
              </InputHorizontal>
            ))}
            {showErrors && noProduct && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {t("products.required")}
              </Text>
            )}
          </Section>
        </Card>
      )}
      {ownClientRequired(entry) && <Card padding={4}>{clientFields}</Card>}
      {isGlobalHolder && (
        <Card padding={4}>
          <InputVertical
            title={t("access.title")}
            description={t("access.description")}
          >
            <InputSingleSelect
              placeholder={t("access.title")}
              value={access}
              defaultOption="available"
              disabled={busy}
              options={accessOptions}
              onValueChange={(value) => {
                const next = AVAILABILITIES.find((state) => state === value);
                if (next) setAccess(next);
              }}
            />
          </InputVertical>
        </Card>
      )}
      <Collapsible title={t("advanced")}>
        <Section gap={4} alignItems="stretch" height="auto">
          {!ownClientRequired(entry) && clientFields}
          <Content
            font="main-ui-action"
            title={t("urls.title")}
            description={t("urls.description")}
          />
          {entry.products.map((product) => (
            <InputVertical key={product.key} title={product.name}>
              <InputTypeIn
                aria-label={t("urls.label", { name: product.name })}
                placeholder={product.url}
                value={urls[product.key] ?? product.url}
                variant={busy ? "disabled" : "primary"}
                onChange={(event) =>
                  setUrls((current) => ({
                    ...current,
                    [product.key]: event.target.value,
                  }))
                }
              />
            </InputVertical>
          ))}
        </Section>
      </Collapsible>
    </>
  );

  return (
    <form
      className="contents"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy) void submit();
      }}
    >
      <CreatePage
        trail={[listCrumb]}
        canLeave={() => !busy}
        parts={{
          title: t("title", { name: entry.name }),
          description: entry.description,
          body,
          footer: (
            <BasicModalFooter
              cancel={
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={() => navigation.go(ADMIN_ROUTES.INTEGRATIONS.path)}
                >
                  {t("cancel")}
                </Button>
              }
              submit={
                <Button type="submit" disabled={busy}>
                  {busy ? t("submitting") : t("submit")}
                </Button>
              }
            />
          ),
        }}
      />
    </form>
  );
}
