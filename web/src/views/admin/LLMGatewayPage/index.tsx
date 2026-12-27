"use client";

import { useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { mutate } from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SettingsLayouts, toast, Section } from "@opal/layouts";
import { Content, InputHorizontal } from "@opal/layouts";
import { Card, InputSwitch, MessageCard } from "@opal/components";
import { usePlans, useTierAtLeast } from "@/lib/tiers/hooks";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useSettings } from "@/lib/settings/hooks";
import { updateAdminSettings } from "@/lib/settings/svc";
import { Tier } from "@/lib/tiers/types";

const route = ADMIN_ROUTES.LLM_GATEWAY;

export default function LLMGatewayPage() {
  const t = useTranslations("admin.llmGateway");
  const plans = usePlans();
  const navigation = useNavigation();
  const settings = useSettings();
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);
  const enabled = settings.llm_gateway_enabled ?? true;

  async function save(checked: boolean) {
    try {
      await updateAdminSettings({ llm_gateway_enabled: checked });
      navigation.refresh();
      await mutate(SWR_KEYS.settings);
    } catch {
      toast.error(t("toasts.settingsUpdateFailed"));
    }
  }

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={route.icon}
        title={t("header.title")}
        description={t("header.description")}
        divider
      />
      <SettingsLayouts.Body>
        <Section gap={3} alignItems="stretch">
          <Content
            font="main-content-emphasis"
            title={t("access.title")}
            description={t("access.description")}
          />
          <Card border="solid" rounding={4}>
            <InputHorizontal
              title={t("access.toggle.title")}
              tag={!enterpriseTier ? plans[Tier.ENTERPRISE].tag : undefined}
              description={t("access.toggle.description")}
              disabled={!enterpriseTier}
              disabledTooltip={t("tierTooltip")}
              withLabel
            >
              <InputSwitch
                id="llm_gateway_enabled"
                checked={enterpriseTier ? enabled : false}
                onCheckedChange={(checked) => {
                  void save(checked);
                }}
              />
            </InputHorizontal>
          </Card>
          <MessageCard variant="info" title={t("scopeNote.title")} />
        </Section>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
