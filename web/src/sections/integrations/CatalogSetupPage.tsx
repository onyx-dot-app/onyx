"use client";

import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Card,
  MessageCard,
  Text,
} from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { Content, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import {
  browseIntegrationCatalogHref,
  customizeTabHref,
  setUpCatalogEntryHref,
} from "@/lib/customize/paths";
import {
  revealFirstError,
  useFinishIntegrationCreate,
} from "@/lib/integrations/create";
import { useIntegrationCatalog } from "@/lib/integrations/hooks";
import type {
  CatalogIntegrationView,
  IntegrationAvailability,
} from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import {
  canSetUpCatalogEntry,
  ownClientRequired,
  productAllowed,
} from "@/lib/integrations/utils";
import CustomizePanel, {
  CreatePage,
} from "@/sections/customize/CustomizePanel";
import { useListCrumb } from "@/sections/customize/useListCrumb";
import CatalogProductPicker, {
  chosenProducts,
} from "@/sections/integrations/CatalogProductPicker";
import { catalogLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import IntegrationAccessFields, {
  availabilityAfterAdd,
} from "@/sections/integrations/IntegrationAccessFields";
import IntegrationAdvancedSection from "@/sections/integrations/IntegrationAdvancedSection";
import IntegrationIdentitySection from "@/sections/integrations/IntegrationIdentitySection";
import IntegrationSection from "@/sections/integrations/IntegrationSection";
import IntegrationSignInSection from "@/sections/integrations/IntegrationSignInSection";
import {
  DEFAULT_SIGN_IN,
  intentOf,
  signInErrors,
  signInPayload,
  type SignInDraft,
} from "@/sections/integrations/signIn";
import { fetchErrorDetail } from "@/lib/fetcher";

interface CatalogSetupPageProps {
  catalogKey: string;
  /** Admin sets up for the organization; Customize sets up the user's own. */
  from: "admin" | "customize";
}

/** The setup page of a catalog entry. Each visit sets up a new integration
 * from the entry, also when the organization has one already: in Customize,
 * the user's own, for a manager too. */
export default function CatalogSetupPage({
  catalogKey,
  from,
}: CatalogSetupPageProps) {
  const t = useTranslations("admin.integrations.catalog");
  const listCrumb = useListCrumb("integrations");
  const own = from === "customize";
  const { data, error, isLoading } = useIntegrationCatalog();
  const entry = data?.find((candidate) => candidate.key === catalogKey);
  if (entry && canSetUpCatalogEntry(entry, from))
    return <CatalogSetupForm entry={entry} own={own} />;
  if (entry) return <CatalogSetupRefused entry={entry} own={own} />;
  return (
    <CustomizePanel
      trail={[listCrumb]}
      title={t("title", { name: catalogKey })}
      loading={isLoading}
      error={error ? t("loadFailed") : false}
      notFound={data && t("notFound")}
    />
  );
}

/** An entry that the user cannot set up here, in the layout of the setup
 * page: why, Back, and the Admin panel for a user who can set it up there. */
function CatalogSetupRefused({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  // A manager sets the entry up for the organization in the Admin panel.
  const inAdmin = own && canSetUpCatalogEntry(entry, "admin");
  const reason = inAdmin
    ? t("refused.inAdmin", { name: entry.name })
    : own && ownClientRequired(entry)
      ? t("askAdmin", { name: entry.name })
      : t("cannotSetUp");
  return (
    <CreatePage
      trail={[listCrumb]}
      parts={{
        title: inAdmin
          ? t("refused.inAdminTitle", { name: entry.name })
          : t("refused.title", { name: entry.name }),
        body: (
          <Card padding={4}>
            <Content
              font="main-ui-action"
              icon={catalogLogo(entry)}
              enlargedIcon
              title={entry.name}
              description={reason}
            />
          </Card>
        ),
        footer: (
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                icon={SvgArrowLeft}
                onClick={() =>
                  navigation.go(
                    own
                      ? customizeTabHref("integrations")
                      : browseIntegrationCatalogHref()
                  )
                }
              >
                {t("refused.back")}
              </Button>
            }
            submit={
              inAdmin ? (
                <Button
                  onClick={() =>
                    navigation.go(setUpCatalogEntryHref(entry.key, "admin"))
                  }
                >
                  {t("refused.openAdmin")}
                </Button>
              ) : undefined
            }
          />
        ),
      }}
    />
  );
}

interface CatalogSetupFormProps {
  entry: CatalogIntegrationView;
  /** The user's own private integration, through the member routes. */
  own: boolean;
}

/** The second screen of the add flow for one entry: the name, the apps of an
 * entry with more than one, the sign-in with its OAuth client and who can use
 * it. The user's own integration gets one sign-in line, and its button sets
 * it up and signs in. */
function CatalogSetupForm({ entry, own }: CatalogSetupFormProps) {
  const t = useTranslations("admin.integrations.catalog");
  const addCopy = useTranslations("admin.integrations.add");
  const accessCopy = useTranslations("admin.integrations.access");
  const connectionCopy = useTranslations("plugins.member.connection");
  const oauthCopy = useTranslations("admin.credentials.oauth.signIn");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const listCrumb = useListCrumb("integrations");
  const finishCreate = useFinishIntegrationCreate();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const [name, setName] = useState(entry.name);
  const [description, setDescription] = useState(entry.description);
  // The OAuth client starts as Onyx's own when the entry needs a client and
  // Onyx has one. An entry that needs no client registers one.
  const [signIn, setSignIn] = useState<SignInDraft>({
    ...DEFAULT_SIGN_IN,
    authMode: "individual",
    authMethod: "oauth2",
    client: ownClientRequired(entry)
      ? "own"
      : entry.needs_oauth_client
        ? "onyx"
        : "discovery",
  });
  // Every app starts selected; the client decides which ones it can serve.
  const [selectedProducts, setSelectedProducts] = useState<ReadonlySet<string>>(
    () => new Set(entry.products.map((product) => product.key))
  );
  const [access, setAccess] = useState<IntegrationAvailability>("available");
  const [showErrors, setShowErrors] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const bodyRef = useRef<HTMLDivElement>(null);

  const ownClient = !own && intentOf(signIn).client === "own";
  const chosen = chosenProducts(entry, selectedProducts, ownClient);
  const noProduct = chosen.size === 0;
  const noAllowedProduct = !entry.products.some((product) =>
    productAllowed(product, ownClient)
  );

  async function submit() {
    setError(null);
    flushSync(() => setShowErrors(true));
    // The user's own integration shows no client fields to fix.
    if (
      !name.trim() ||
      (!own && signInErrors(signIn).length > 0) ||
      noProduct
    ) {
      revealFirstError(bodyRef.current);
      return;
    }
    setBusy(true);
    try {
      await finishCreate({
        own,
        signIn,
        request: {
          // A scoped manager's integration starts Off, given to the manager.
          state:
            isGlobalHolder && !own
              ? availabilityAfterAdd(access, signIn)
              : undefined,
          name: name.trim(),
          description: description.trim() || null,
          ...signInPayload(signIn),
          config: {
            shape: "mcp_server",
            catalog_key: entry.key,
            transport: "STREAMABLE_HTTP",
            products: entry.products.map((product) => ({
              key: product.key,
              enabled: chosen.has(product.key),
            })),
          },
        },
      });
    } catch (error) {
      setError(
        fetchErrorDetail(error) ??
          t("createFailed", { name: name.trim() || entry.name })
      );
      setBusy(false);
    }
  }

  const signInWith = oauthCopy("title", { source: entry.name });
  const cancelHref = own
    ? customizeTabHref("integrations")
    : browseIntegrationCatalogHref();
  // No app would stay on: none is selected, or the client serves none.
  const productError =
    showErrors && noProduct
      ? noAllowedProduct
        ? (stateCopy.productReason("needs_own_client") ?? "")
        : t("products.required")
      : null;
  const appsCard = entry.products.length > 1 && (
    <IntegrationSection
      title={t("products.title")}
      footer={
        productError && (
          <Text as="p" font="secondary-body" color="status-error-05">
            {productError}
          </Text>
        )
      }
    >
      <CatalogProductPicker
        entry={entry}
        ownClient={ownClient}
        selected={selectedProducts}
        onSelectedChange={(next) => {
          setSelectedProducts(next);
          setError(null);
        }}
        own={own}
        disabled={busy}
      />
    </IntegrationSection>
  );
  // With no Apps card, the error shows with the sign-in, whose client
  // decides which apps can be on.
  const signInError = error ?? (appsCard ? null : productError);
  const body = (
    <Section ref={bodyRef} gap={4} alignItems="stretch" height="auto">
      {own ? (
        <>
          {appsCard}
          {/* The user's own integration has one sign-in, with nothing to
              fill. */}
          <Card padding={4}>
            <Section gap={4} alignItems="stretch" height="auto">
              <Content
                font="main-ui-action"
                icon={catalogLogo(entry)}
                enlargedIcon
                title={signInWith}
                description={t("ownSignIn", { name: entry.name })}
              />
              {signInError && (
                <MessageCard variant="warning" title={signInError} />
              )}
            </Section>
          </Card>
        </>
      ) : (
        <>
          <IntegrationIdentitySection
            icon={catalogLogo(entry)}
            name={name}
            onNameChange={(value) => {
              setName(value);
              setError(null);
            }}
            description={description}
            onDescriptionChange={setDescription}
            showErrors={showErrors}
            disabled={busy}
          />
          {appsCard}
          <IntegrationSignInSection
            draft={signIn}
            onChange={(next) => {
              setSignIn(next);
              setError(null);
            }}
            shape="mcp_server"
            showErrors={showErrors}
            disabled={busy}
            catalog={entry}
            catalogProducts={selectedProducts}
            error={signInError ?? undefined}
          />
        </>
      )}
      {!own && isGlobalHolder && (
        <IntegrationSection title={accessCopy("title")}>
          <IntegrationAccessFields
            name={name.trim()}
            policy={access}
            onPolicyChange={setAccess}
            createSignIn={signIn}
            disabled={busy}
          />
        </IntegrationSection>
      )}
      {!own && (
        <IntegrationAdvancedSection
          signIn={signIn}
          onSignInChange={setSignIn}
          transport={null}
          serverAuthentication={null}
          disabled={busy}
        />
      )}
    </Section>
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
          title: own
            ? connectionCopy("connect.ariaLabel", { name: entry.name })
            : t("title", { name: entry.name }),
          description: own
            ? addCopy("personal", {
                share: isGlobalHolder || isScopedManager ? "yes" : "no",
              })
            : entry.description,
          body,
          footer: (
            <BasicModalFooter
              cancel={
                <Button
                  prominence="secondary"
                  disabled={busy}
                  onClick={() => navigation.go(cancelHref)}
                >
                  {addCopy("cancel")}
                </Button>
              }
              submit={
                <Button
                  type="submit"
                  disabled={busy}
                  icon={own && busy ? IconLoader : undefined}
                >
                  {own ? signInWith : busy ? t("submitting") : t("submit")}
                </Button>
              }
            />
          ),
        }}
      />
    </form>
  );
}
