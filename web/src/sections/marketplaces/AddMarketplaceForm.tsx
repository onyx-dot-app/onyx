"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Collapsible,
  InputSingleSelect,
  InputTypeIn,
  MessageCard,
  Text,
  TextButton,
} from "@opal/components";
import { InputVertical, Section } from "@opal/layouts";
import { SvgArrowLeft } from "@opal/icons";
import { useSeeds } from "@/lib/dev/hooks";
import {
  demoRepository,
  workshopRepository,
} from "@/lib/dev/marketplaceExamples";
import { createMarketplace, previewMarketplace } from "@/lib/marketplaces/api";
import { useMarketplaceCopy } from "@/lib/marketplaces/hooks";
import { usePanel } from "@/lib/customize/hooks";
import type {
  MarketplaceCreateRequest,
  MarketplaceDefaultPolicy,
  MarketplaceDetail,
  MarketplacePreview as Preview,
  MarketplaceScope,
} from "@/lib/marketplaces/types";
import {
  MARKETPLACE_DEFAULT_POLICIES,
  isMarketplaceDefaultPolicy,
} from "@/lib/marketplaces/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { usePolicyOptions } from "@/lib/skills/hooks";
import { Permission } from "@/lib/types";
import MarketplacePreview from "@/sections/marketplaces/MarketplacePreview";
import {
  CreatePage,
  type CreatePageChrome,
} from "@/sections/customize/CustomizePanel";

// Anthropic's official Claude Code plugin marketplace.
const OFFICIAL_MARKETPLACE = "anthropics/claude-plugins-official";

interface AddMarketplaceFormProps {
  onClose: () => void;
  onAdded: (marketplace: MarketplaceDetail) => void;
  page: CreatePageChrome;
}

/** Adds a marketplace on its own page: the source, then a confirm step with the
 * resolved source and each entry. */
export function AddMarketplaceForm({
  onClose,
  onAdded,
  page,
}: AddMarketplaceFormProps) {
  const t = useTranslations("plugins.marketplaces.add");
  const scopeCopy = useTranslations("plugins.marketplaces.scope");
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_PLUGINS);
  const policyOptions = usePolicyOptions({
    levels: MARKETPLACE_DEFAULT_POLICIES,
  });
  const [fields, setFields] = useState({ repository: "", folder: "", ref: "" });
  const panel = usePanel();
  // In the admin panel an organization-wide plugin manager adds for the
  // organization by default. Only the manager sees a personal marketplace.
  const [scope, setScope] = useState<MarketplaceScope>(
    panel === "admin" && isGlobalHolder ? "company" : "personal"
  );
  const [policy, setPolicy] = useState<MarketplaceDefaultPolicy>("AVAILABLE");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState<"preview" | "add" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const copy = useMarketplaceCopy();
  const { marketplaceDemo } = useSeeds();
  const [local, setLocal] = useState(false);
  const errorRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    errorRef.current?.scrollIntoView?.({ block: "nearest" });
  }, [error]);

  async function run(
    next: "preview" | "add",
    failure: string,
    call: () => Promise<void>
  ) {
    setBusy(next);
    setError(null);
    try {
      await call();
    } catch (caught) {
      setError(copy.describeError(caught, failure));
    } finally {
      setBusy(null);
    }
  }

  const resolve = () =>
    run("preview", t("previewFailed"), async () => {
      const source = {
        repository: fields.repository.trim(),
        folder: fields.folder.trim() || null,
        ref: fields.ref.trim() || null,
      };
      const demo =
        marketplaceDemo && demoRepository(source.repository)
          ? marketplaceDemo
          : undefined;
      setLocal(!!demo);
      setPreview(
        demo ? demo.preview(source) : await previewMarketplace(source)
      );
    });

  const add = (resolved: Preview) => {
    const company = isGlobalHolder && scope === "company";
    return run("add", t("addFailed"), async () => {
      const request: MarketplaceCreateRequest = {
        repository: resolved.repository,
        folder: resolved.folder,
        ref: resolved.ref,
        scope: company ? "company" : "personal",
        name: resolved.name,
        default_installation_policy: company ? policy : null,
      };
      if (local && !marketplaceDemo)
        throw new Error("Marketplace examples are off.");
      onAdded(
        local && marketplaceDemo
          ? marketplaceDemo.create(request)
          : await createMarketplace(request)
      );
    });
  };

  const disabled = busy !== null;
  const duplicate = preview?.added_company
    ? t("duplicate.company")
    : preview?.added_personal && !(isGlobalHolder && scope === "company")
      ? t("duplicate.personal")
      : null;

  const sourceField = (key: "repository" | "folder" | "ref") => (
    <InputVertical
      withLabel
      title={t(`${key}.title`)}
      suffix={key === "repository" ? undefined : "optional"}
      description={t(`${key}.description`)}
    >
      <InputTypeIn
        aria-label={t(`${key}.title`)}
        placeholder={t(`${key}.placeholder`)}
        value={fields[key]}
        variant={disabled ? "disabled" : "primary"}
        onChange={(event) =>
          setFields({ ...fields, [key]: event.target.value })
        }
      />
    </InputVertical>
  );

  return (
    <CreatePage
      {...page}
      canLeave={() => !disabled}
      parts={{
        title: preview ? t("confirmTitle") : t("title"),
        description: preview ? t("confirmDescription") : t("description"),
        body: (
          <>
            {error && (
              <Section
                ref={errorRef}
                role="alert"
                height="auto"
                alignItems="start"
              >
                <Text as="p" font="secondary-body" color="status-error-05">
                  {error}
                </Text>
              </Section>
            )}
            {!preview ? (
              <Card padding={2}>
                <Section gap={3} alignItems="stretch" height="auto">
                  {sourceField("repository")}
                  <Section width="fit" height="auto">
                    <TextButton
                      disabled={disabled}
                      // A folder or ref of another repository would not
                      // match the official one.
                      onClick={() =>
                        setFields({
                          repository: OFFICIAL_MARKETPLACE,
                          folder: "",
                          ref: "",
                        })
                      }
                    >
                      {t("official")}
                    </TextButton>
                    {marketplaceDemo && (
                      <TextButton
                        disabled={disabled}
                        onClick={() =>
                          setFields({
                            repository: workshopRepository,
                            folder: "",
                            ref: "",
                          })
                        }
                      >
                        {workshopRepository}
                      </TextButton>
                    )}
                  </Section>
                  <Collapsible title={t("advanced")} defaultOpen={false}>
                    <Section gap={3} alignItems="stretch" height="auto">
                      {sourceField("folder")}
                      {sourceField("ref")}
                    </Section>
                  </Collapsible>
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("privateNote")}
                  </Text>
                </Section>
              </Card>
            ) : (
              <>
                {isGlobalHolder && preview.status === "complete" && (
                  <Card padding={2}>
                    <Section gap={3} alignItems="stretch" height="auto">
                      <InputVertical
                        title={t("scope.title")}
                        description={t(`scope.${scope}Description`)}
                      >
                        <InputSingleSelect
                          placeholder={t("scope.title")}
                          value={scope}
                          defaultOption="personal"
                          disabled={disabled}
                          options={[
                            { value: "personal", title: scopeCopy("personal") },
                            { value: "company", title: scopeCopy("company") },
                          ]}
                          onValueChange={(value) =>
                            setScope(
                              value === "company" ? "company" : "personal"
                            )
                          }
                        />
                      </InputVertical>
                      {scope === "company" && (
                        <InputVertical
                          title={t("defaultAccess.title")}
                          description={t("defaultAccess.description")}
                        >
                          <InputSingleSelect
                            placeholder={t("defaultAccess.title")}
                            value={policy}
                            defaultOption="AVAILABLE"
                            disabled={disabled}
                            options={policyOptions}
                            onValueChange={(value) => {
                              if (isMarketplaceDefaultPolicy(value))
                                setPolicy(value);
                            }}
                          />
                        </InputVertical>
                      )}
                    </Section>
                  </Card>
                )}
                {duplicate && (
                  <MessageCard
                    variant="info"
                    outerPadding={1}
                    innerPadding={1}
                    title={duplicate}
                  />
                )}
                <MarketplacePreview preview={preview} />
              </>
            )}
          </>
        ),
        footer: !preview ? (
          <>
            <Button
              prominence="secondary"
              disabled={disabled}
              onClick={onClose}
            >
              {t("cancel")}
            </Button>
            <Button
              disabled={disabled || fields.repository.trim() === ""}
              onClick={() => void resolve()}
            >
              {busy === "preview" ? t("previewing") : t("continue")}
            </Button>
          </>
        ) : (
          <>
            <Button
              prominence="secondary"
              icon={SvgArrowLeft}
              disabled={disabled}
              onClick={() => {
                setPreview(null);
                setError(null);
              }}
            >
              {t("back")}
            </Button>
            <Button
              disabled={
                disabled || preview.status !== "complete" || duplicate !== null
              }
              onClick={() => void add(preview)}
            >
              {busy === "add" ? t("adding") : t("submit")}
            </Button>
          </>
        ),
      }}
    />
  );
}
