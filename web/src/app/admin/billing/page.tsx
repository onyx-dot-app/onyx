"use client";

import { useNavigation, useSearchParams } from "@opal/navigation";
import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { mutate } from "swr";
import { SettingsLayouts, toast, Section } from "@opal/layouts";
import { SvgArrowUpCircle, SvgWallet } from "@opal/icons";
import type { IconProps } from "@opal/types";
import {
  useBillingInformation,
  useLicense,
  hasActiveSubscription,
  canRenewSubscription,
  claimLicense,
  createCheckoutSession,
  mayResubscribe,
} from "@/lib/billing";
import { NEXT_PUBLIC_CLOUD_ENABLED } from "@/lib/constants";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useUser } from "@/providers/UserProvider";
import { Presence, LinkButton, MessageCard, Text } from "@opal/components";

import PlansView from "./PlansView";
import CheckoutView from "./CheckoutView";
import BillingDetailsView from "./BillingDetailsView";
import DowngradeToCommunityLink from "@/app/admin/billing/DowngradeToCommunityLink";
import LicenseActivationCard from "./LicenseActivationCard";
import "./billing.css";

const BILLING_ACTIVATING_KEY = "billing_license_activating_until";

type BillingView = "plans" | "details" | "checkout" | null;

interface ViewConfig {
  icon: React.FunctionComponent<IconProps>;
  title: string;
  showBackButton: boolean;
}

const SUPPORT_EMAIL = "support@onyx.app";

function FooterLinks({
  hasSubscription,
  onActivateLicense,
  hideLicenseLink,
}: {
  hasSubscription?: boolean;
  onActivateLicense?: () => void;
  hideLicenseLink?: boolean;
}) {
  const t = useTranslations("admin.billing");
  const { user } = useUser();
  const licenseText = hasSubscription
    ? t("footer.updateLicenseKey.label")
    : t("footer.activateLicenseKey.label");
  const billingHelpHref = `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(
    `[Billing] support for ${user?.email ?? "unknown"}`
  )}`;

  return (
    <Section flexDirection="row" justifyContent="center" gap={4} height="auto">
      {onActivateLicense && !hideLicenseLink && (
        <>
          <Text font="secondary-body" color="text-03">
            {t("footer.licenseKeyPrompt.label")}
          </Text>
          <LinkButton onClick={onActivateLicense} external={false}>
            {licenseText}
          </LinkButton>
        </>
      )}
      <DowngradeToCommunityLink />
      <LinkButton href={billingHelpHref}>
        {t("footer.billingHelp.label")}
      </LinkButton>
    </Section>
  );
}

export default function BillingPage() {
  const t = useTranslations("admin.billing");
  const navigation = useNavigation();
  const searchParams = useSearchParams();
  // Start with null view to prevent flash - will be set once data loads
  const [view, setView] = useState<BillingView | null>(null);
  const [showLicenseActivationInput, setShowLicenseActivationInput] =
    useState(false);
  const [licenseCardAutoOpened, setLicenseCardAutoOpened] = useState(false);
  const [isActivating, setIsActivating] = useState<boolean>(false);
  const [isClaimingLicense, setIsClaimingLicense] = useState<boolean>(false);

  const {
    data: billingData,
    isLoading: billingLoading,
    error: billingError,
    refresh: refreshBilling,
  } = useBillingInformation();
  const {
    data: licenseData,
    isLoading: licenseLoading,
    refresh: refreshLicense,
  } = useLicense();

  const isLoading = billingLoading || licenseLoading;
  const billing =
    billingData && hasActiveSubscription(billingData) ? billingData : null;
  const hasSubscription = billing !== null;
  const isSelfHosted = !NEXT_PUBLIC_CLOUD_ENABLED;

  const hasManualLicense = licenseData?.source === "manual_upload";

  const isAirGapped = !!(hasManualLicense && billingError);

  const hasStripeError = !!(
    isSelfHosted &&
    licenseData?.has_license &&
    billingError &&
    !hasManualLicense
  );

  // Manual license without active Stripe subscription
  // Stripe-dependent actions (manage plan, update seats) won't work
  const isManualLicenseOnly = !!(hasManualLicense && !hasSubscription);

  const canRenew = canRenewSubscription(licenseData, billing);
  const canResubscribe =
    !isSelfHosted &&
    !hasSubscription &&
    billingData !== undefined &&
    mayResubscribe(billingData);

  // A renewed license can arrive while the checkout form is open.
  useEffect(() => {
    if (view === "checkout" && !canRenew) setView("details");
  }, [view, canRenew]);

  const changeView = (newView: "plans" | "details" | "checkout") => {
    if (newView === view) return;
    setView(newView);
  };

  // Set initial view based on subscription status (only once when data first loads)
  useEffect(() => {
    if (!isLoading && view === null) {
      const shouldShowDetails =
        hasSubscription || (isSelfHosted && licenseData?.has_license);
      setView(shouldShowDetails ? "details" : "plans");
    }
  }, [
    isLoading,
    hasSubscription,
    isSelfHosted,
    licenseData?.has_license,
    view,
  ]);

  // Read activating state from sessionStorage after mount (avoids SSR hydration mismatch)
  useEffect(() => {
    const raw = sessionStorage.getItem(BILLING_ACTIVATING_KEY);
    if (!raw) return;
    if (Number(raw) > Date.now()) {
      setIsActivating(true);
    } else {
      sessionStorage.removeItem(BILLING_ACTIVATING_KEY);
    }
  }, []);

  useEffect(() => {
    if (hasStripeError && !showLicenseActivationInput) {
      setLicenseCardAutoOpened(true);
      setShowLicenseActivationInput(true);
    }
  }, [hasStripeError, showLicenseActivationInput]);

  // The return flow removes its own parameters from the URL, which runs its
  // effect again. Only a page that is gone stops the flow.
  const unmountedRef = useRef(false);
  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
    };
  }, []);

  useEffect(() => {
    const sessionId = searchParams.get("session_id");
    const portalReturn = searchParams.get("portal_return");

    if (!sessionId && !portalReturn) return;

    navigation.go("/admin/billing", { replace: true, scroll: false });

    const isCancelled = () => unmountedRef.current;

    const handleBillingReturn = async () => {
      if (!NEXT_PUBLIC_CLOUD_ENABLED) {
        // Retry up to 3 times with 2s backoff. The license may not be available
        // immediately if the Stripe webhook hasn't finished processing yet
        // (redirect and webhook fire nearly simultaneously).
        let lastError: Error | null = null;
        for (let attempt = 0; attempt < 3; attempt++) {
          if (isCancelled()) return;
          try {
            // After checkout, exchange session_id for license; after portal, re-sync license
            await claimLicense(sessionId ?? undefined);
            if (isCancelled()) return;
            // A refresh that fails is not a claim that failed.
            await refreshLicense().catch(() => undefined);
            // Refresh settings so EE-gated UI (e.g. sidebar) updates immediately.
            navigation.refresh();
            mutate(SWR_KEYS.settings);
            mutate(SWR_KEYS.enterpriseSettings);
            changeView("details");
            lastError = null;
            break;
          } catch (err) {
            lastError = err instanceof Error ? err : new Error("Unknown error");
            if (attempt < 2) {
              await new Promise((resolve) => setTimeout(resolve, 2000));
            }
          }
        }
        if (isCancelled()) return;
        if (lastError) {
          console.error(
            "Failed to sync license after billing return:",
            lastError
          );
          // Show an activating banner and keep retrying in the background.
          sessionStorage.setItem(
            BILLING_ACTIVATING_KEY,
            String(Date.now() + 120_000)
          );
          setIsActivating(true);
        }
      }
      if (!isCancelled()) await refreshBilling().catch(() => undefined);
    };
    setIsClaimingLicense(true);
    handleBillingReturn().finally(() => {
      if (!isCancelled()) setIsClaimingLicense(false);
    });
    // changeView intentionally omitted: it only calls stable state setters and the
    // effect runs at most once (when session_id/portal_return params are present).
  }, [searchParams, navigation, refreshBilling, refreshLicense]);

  useEffect(() => {
    if (!isActivating) return;

    let requestInFlight = false;

    const intervalId = setInterval(async () => {
      if (requestInFlight) return;
      const raw = sessionStorage.getItem(BILLING_ACTIVATING_KEY);
      if (!raw || Number(raw) <= Date.now()) {
        // Expired — stop immediately without waiting for React cleanup
        clearInterval(intervalId);
        sessionStorage.removeItem(BILLING_ACTIVATING_KEY);
        setIsActivating(false);
        return;
      }
      requestInFlight = true;
      try {
        await claimLicense(undefined);
        // The renewed state has to be on the page before renewal is offered again.
        await Promise.all([refreshLicense(), refreshBilling()]);
        sessionStorage.removeItem(BILLING_ACTIVATING_KEY);
        setIsActivating(false);
        // Refresh settings so EE-gated UI (e.g. sidebar) updates immediately.
        navigation.refresh();
        mutate(SWR_KEYS.settings);
        mutate(SWR_KEYS.enterpriseSettings);
        changeView("details");
      } catch (err) {
        // License not ready yet — keep polling. Log so unexpected failures
        // (network errors, 500s) are distinguishable from expected 404s.
        console.debug("License activation poll: will retry", err);
      } finally {
        requestInFlight = false;
      }
    }, 15_000);

    return () => clearInterval(intervalId);
  }, [isActivating]);

  const handleRefresh = async () => {
    await Promise.all([
      refreshBilling(),
      isSelfHosted ? refreshLicense() : Promise.resolve(),
    ]);
  };

  // An expired instance still works through grace, so the renewal it is waiting
  // on is fetched on arrival rather than left for the admin to click Sync.
  // Fires once per mount. The endpoint's cooldown absorbs reload loops.
  const [graceSyncAttempted, setGraceSyncAttempted] = useState(false);
  const [isGraceSyncing, setIsGraceSyncing] = useState(false);

  useEffect(() => {
    if (
      !isSelfHosted ||
      graceSyncAttempted ||
      licenseData?.expiry_warning_stage !== "grace"
    ) {
      return;
    }
    setGraceSyncAttempted(true);
    setIsGraceSyncing(true);
    claimLicense(undefined)
      .then(() => handleRefresh())
      .catch((error: unknown) =>
        toast.error(
          error instanceof Error ? error.message : t("toasts.licenseSyncFailed")
        )
      )
      .finally(() => setIsGraceSyncing(false));
  }, [isSelfHosted, graceSyncAttempted, licenseData?.expiry_warning_stage, t]);

  // Hide license activation card when Stripe connection is restored (only if auto-opened)
  useEffect(() => {
    if (
      !hasStripeError &&
      !isAirGapped &&
      showLicenseActivationInput &&
      licenseCardAutoOpened &&
      !isLoading
    ) {
      if (billingData && hasActiveSubscription(billingData)) {
        setLicenseCardAutoOpened(false);
        setShowLicenseActivationInput(false);
      }
    }
  }, [
    hasStripeError,
    isAirGapped,
    showLicenseActivationInput,
    licenseCardAutoOpened,
    isLoading,
    billingData,
  ]);

  const handleLicenseActivated = () => {
    refreshLicense();
    refreshBilling();
    // Refresh settings so EE-gated UI (e.g. sidebar) updates immediately.
    navigation.refresh();
    mutate(SWR_KEYS.settings);
    mutate(SWR_KEYS.enterpriseSettings);
    changeView("details");
  };

  // The control plane answers with a checkout, or with the page that settles
  // an overdue invoice.
  const handleResubscribe = async () => {
    try {
      const { stripe_checkout_url } = await createCheckoutSession();
      navigation.load(stripe_checkout_url);
    } catch (error) {
      console.error("Failed to start resubscription:", error);
      toast.error(
        error instanceof Error ? error.message : t("toasts.portalFailed")
      );
    }
  };

  const getViewConfig = (): ViewConfig => {
    if (isLoading || view === null) {
      return {
        icon: SvgWallet,
        title: t("header.plansBilling.title"),
        showBackButton: false,
      };
    }
    switch (view) {
      case "checkout":
        return {
          icon: SvgWallet,
          title: t("header.renewPlan.title"),
          showBackButton: false,
        };
      case "plans":
        return {
          icon: hasSubscription ? SvgWallet : SvgArrowUpCircle,
          title: hasSubscription
            ? t("header.viewPlans.title")
            : t("header.upgradePlan.title"),
          showBackButton: !!(
            hasSubscription ||
            (isSelfHosted && licenseData?.has_license)
          ),
        };
      case "details":
        return {
          icon: SvgWallet,
          title: t("header.plansBilling.title"),
          showBackButton: false,
        };
    }
  };

  const viewConfig = getViewConfig();

  const handleBack = () => {
    const hasEntitlement =
      hasSubscription || (isSelfHosted && licenseData?.has_license);
    if (view === "plans" && hasEntitlement) {
      changeView("details");
    }
  };

  const renderContent = () => {
    if (isLoading || view === null) return null;

    const views: Record<typeof view, React.ReactNode> = {
      checkout: licenseData && (
        <CheckoutView
          license={licenseData}
          onCancel={() => changeView("details")}
        />
      ),
      plans: (
        <PlansView
          isCurrentPlan={hasSubscription || !!licenseData?.has_license}
          onRenew={canResubscribe ? handleResubscribe : undefined}
          hideFeatures={showLicenseActivationInput}
        />
      ),
      details: (
        <BillingDetailsView
          billing={billing ?? undefined}
          license={licenseData ?? undefined}
          onViewPlans={() => changeView("plans")}
          onRefresh={handleRefresh}
          onRenew={
            canRenew && !isGraceSyncing && !isActivating && !isClaimingLicense
              ? () => changeView("checkout")
              : undefined
          }
          isAirGapped={isAirGapped}
          isManualLicenseOnly={isManualLicenseOnly}
          hasStripeError={hasStripeError}
          isGraceSyncing={isGraceSyncing}
          licenseCard={
            isManualLicenseOnly ? (
              <LicenseActivationCard
                isOpen
                onSuccess={handleLicenseActivated}
                license={licenseData ?? undefined}
                onClose={() => {}}
                hideClose
              />
            ) : undefined
          }
        />
      ),
    };

    return <div className="w-full">{views[view]}</div>;
  };

  const renderFooter = () => {
    if (isLoading || view === null) return null;
    return (
      <>
        {showLicenseActivationInput && !isManualLicenseOnly && (
          <Presence>
            <LicenseActivationCard
              isOpen={showLicenseActivationInput}
              onSuccess={handleLicenseActivated}
              license={licenseData ?? undefined}
              onClose={() => {
                setLicenseCardAutoOpened(false);
                setShowLicenseActivationInput(false);
              }}
            />
          </Presence>
        )}
        <FooterLinks
          hasSubscription={hasSubscription || !!licenseData?.has_license}
          onActivateLicense={
            isSelfHosted ? () => setShowLicenseActivationInput(true) : undefined
          }
          hideLicenseLink={
            isManualLicenseOnly ||
            showLicenseActivationInput ||
            (view === "plans" &&
              (hasSubscription || !!licenseData?.has_license))
          }
        />
      </>
    );
  };

  return (
    <SettingsLayouts.Root loading={isLoading || view === null}>
      <SettingsLayouts.Header
        icon={viewConfig.icon}
        title={viewConfig.title}
        cancel={viewConfig.showBackButton && handleBack}
        divider
      />
      <SettingsLayouts.Body>
        <div className="flex flex-col items-center gap-6">
          {isActivating && (
            <MessageCard
              variant="warning"
              title={t("activatingBanner.title")}
              description={t("activatingBanner.description")}
              onClose={() => {
                sessionStorage.removeItem(BILLING_ACTIVATING_KEY);
                setIsActivating(false);
              }}
            />
          )}
          {renderContent()}
          {renderFooter()}
        </div>
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
