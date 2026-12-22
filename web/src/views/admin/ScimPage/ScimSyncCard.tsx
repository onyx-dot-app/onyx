import { useEffect, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SvgCheckCircle, SvgClock, SvgKey, SvgRefreshCw } from "@opal/icons";
import { ContentAction, InputVertical, Section } from "@opal/layouts";
import {
  Button,
  Card,
  CopyButton,
  Divider,
  InputTypeIn,
  Text,
} from "@opal/components";
import { timeAgo } from "@opal/time";

const SCIM_BASE_PATH = "/scim/v2";

interface ScimSyncCardProps {
  hasToken: boolean;
  isConnected: boolean;
  lastUsedAt: string | null;
  idpDomain: string | null;
  isSubmitting: boolean;
  onGenerate: () => void;
  onRegenerate: () => void;
}

export default function ScimSyncCard({
  hasToken,
  isConnected,
  lastUsedAt,
  idpDomain,
  isSubmitting,
  onGenerate,
  onRegenerate,
}: ScimSyncCardProps) {
  const t = useTranslations("admin.scim");
  const locale = useLocale();
  // The identity provider calls SCIM at the address that users open.
  const [origin, setOrigin] = useState("");
  useEffect(() => setOrigin(window.location.origin), []);
  const baseUrl = `${origin}${SCIM_BASE_PATH}`;

  return (
    <Card border="solid" rounding={4}>
      <Section alignItems="start" height="fit" gap={3}>
        <ContentAction
          font="main-ui-action"
          title={t("card.title")}
          description={t("card.description")}
          padding={0}
          rightChildren={
            hasToken ? (
              <Button
                variant="danger"
                prominence="secondary"
                onClick={onRegenerate}
                icon={SvgRefreshCw}
              >
                {t("card.regenerate.label")}
              </Button>
            ) : (
              <Button
                disabled={isSubmitting}
                rightIcon={SvgKey}
                onClick={onGenerate}
              >
                {t("card.generate.label")}
              </Button>
            )
          }
        />

        <InputVertical
          title={t("card.baseUrl.title")}
          description={t("card.baseUrl.description")}
        >
          <InputTypeIn
            aria-label={t("card.baseUrl.title")}
            value={baseUrl}
            variant="readOnly"
            monospace
            rightChildren={
              <CopyButton
                size="sm"
                tooltip={t("card.baseUrl.copy.tooltip")}
                getCopyText={() => baseUrl}
              />
            }
          />
        </InputVertical>

        {hasToken && (
          <>
            <Divider paddingParallel={0} paddingPerpendicular={0} />

            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="end"
              gap={4}
            >
              <Section alignItems="start" gap={0} width="fit">
                {isConnected ? (
                  <SvgCheckCircle
                    size={15}
                    className="text-status-success-05"
                  />
                ) : (
                  <SvgClock size={15} className="text-theme-amber-05" />
                )}
                <Text as="p" font="main-ui-body" color="text-04">
                  {isConnected
                    ? t("card.connected.label")
                    : t("card.waiting.label")}
                </Text>
              </Section>

              <Section alignItems="end" gap={0} width="fit">
                {isConnected ? (
                  <>
                    {idpDomain && (
                      <Text as="p" font="secondary-action" color="text-03">
                        {idpDomain}
                      </Text>
                    )}
                    <Text as="p" font="secondary-body" color="text-03">
                      {timeAgo(lastUsedAt, locale) ?? ""}
                    </Text>
                  </>
                ) : (
                  <div className="max-w-[240px]">
                    <Text
                      as="p"
                      font="secondary-body"
                      color="text-03"
                      textPosition="text-end"
                    >
                      {t("card.waiting.description")}
                    </Text>
                  </div>
                )}
              </Section>
            </Section>
          </>
        )}
      </Section>
    </Card>
  );
}
