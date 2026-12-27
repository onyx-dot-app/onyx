"use client";

import { useNavigation } from "@opal/navigation";
import { useState, useEffect } from "react";
import { useTranslations } from "next-intl";
import { InputHorizontal, Section } from "@opal/layouts";
import {
  Button,
  Divider,
  InputChoice,
  InputNumber,
  Text,
} from "@opal/components";
import Card from "@/refresh-components/cards/Card";
import { SvgOrganization } from "@opal/icons";
import { createCheckoutSession } from "@/lib/billing/svc";
import { useUser } from "@/providers/UserProvider";
import type { LicenseStatus, PlanType } from "@/lib/billing/types";
import useUsers from "@/hooks/useUsers";

interface CheckoutViewProps {
  /** The lapsed license. Its billing period and seats are the starting values. */
  license: LicenseStatus;
  onCancel: () => void;
}

/** Renews a lapsed subscription. Stripe shows the price, which this page does not know. */
export default function CheckoutView({ license, onCancel }: CheckoutViewProps) {
  const t = useTranslations("admin.billing");
  const navigation = useNavigation();
  const { user } = useUser();
  const { data: usersData } = useUsers({ includeApiKeys: false });

  const acceptedUsers =
    usersData?.accepted?.filter((u) => u.is_active).length ?? 0;
  const slackUsers =
    usersData?.slack_users?.filter((u) => u.is_active).length ?? 0;
  const minRequiredSeats = Math.max(1, acceptedUsers + slackUsers);

  const [billingPeriod, setBillingPeriod] = useState<PlanType>(
    license.plan_type ?? "annual"
  );
  const [seats, setSeats] = useState(Math.max(minRequiredSeats, license.seats));
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Update seats if minRequiredSeats changes (e.g., after user data loads)
  useEffect(() => {
    if (seats < minRequiredSeats) {
      setSeats(minRequiredSeats);
    }
  }, [minRequiredSeats, seats]);

  const handleSubmit = async () => {
    setIsSubmitting(true);
    setError(null);

    try {
      const response = await createCheckoutSession({
        billing_period: billingPeriod,
        seats,
        email: user?.email,
      });

      if (response.stripe_checkout_url) {
        navigation.load(response.stripe_checkout_url);
      } else {
        throw new Error("Invalid response from checkout session");
      }
    } catch (err) {
      console.error("Error creating checkout session:", err);
      setError(
        err instanceof Error
          ? err.message
          : t("checkout.createSessionFailed.error")
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Card padding={0} gap={0} alignItems="stretch">
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="start"
        padding={4}
        height="auto"
      >
        <Section
          flexDirection="column"
          alignItems="start"
          gap={1}
          height="auto"
          width="fit"
        >
          <SvgOrganization size={24} />
          <Text font="heading-headline" color="text-04">
            {t("checkout.plan.title")}
          </Text>
        </Section>
        <Button prominence="secondary" onClick={onCancel}>
          {t("checkout.cancel.label")}
        </Button>
      </Section>

      <div className="billing-content-area">
        <Section
          flexDirection="column"
          alignItems="stretch"
          gap={4}
          padding={4}
          height="auto"
        >
          <InputHorizontal title={t("checkout.billingCycle.title")}>
            <InputChoice
              label={t("checkout.billingCycle.title")}
              value={billingPeriod}
              onValueChange={setBillingPeriod}
              options={[
                { value: "monthly", label: t("checkout.monthly.label") },
                { value: "annual", label: t("checkout.annual.label") },
              ]}
            />
          </InputHorizontal>

          <Divider paddingParallel={0} paddingPerpendicular={0} />

          <InputHorizontal
            title={t("checkout.seats.title")}
            description={t("checkout.seats.description", {
              count: minRequiredSeats,
            })}
            withLabel
          >
            <InputNumber
              value={seats}
              onChange={(v) => setSeats(v ?? minRequiredSeats)}
              min={minRequiredSeats}
              defaultValue={minRequiredSeats}
              showReset
            />
          </InputHorizontal>
        </Section>
      </div>

      <Section
        flexDirection="row"
        alignItems="center"
        justifyContent={error ? "between" : "end"}
        padding={4}
        height="auto"
      >
        {error && (
          <Text font="secondary-body" color="status-error-05">
            {error}
          </Text>
        )}
        <Button disabled={isSubmitting} onClick={handleSubmit}>
          {isSubmitting
            ? t("checkout.loading.label")
            : t("checkout.continueToPayment.label")}
        </Button>
      </Section>
    </Card>
  );
}
