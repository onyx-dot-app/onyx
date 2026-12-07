"use client";

import { useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { SettingsLayouts } from "@opal/layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { DocumentSetCreationForm } from "@/app/admin/documents/sets/DocumentSetCreationForm";
import { useConnectorStatus } from "@/lib/hooks";
import { PageLoader } from "@opal/loaders";
import { ErrorCallout } from "@/components/ErrorCallout";
import { refreshDocumentSets } from "@/app/admin/documents/sets/hooks";
import CardSection from "@/components/admin/CardSection";
import { useSettings } from "@/lib/settings/hooks";

const route = ADMIN_ROUTES.DOCUMENT_SETS;

function Main() {
  const t = useTranslations("admin.documents");
  const navigation = useNavigation();
  const { vectorDbEnabled } = useSettings();

  const {
    data: ccPairs,
    isLoading: isCCPairsLoading,
    error: ccPairsError,
  } = useConnectorStatus(30000, vectorDbEnabled);

  if (vectorDbEnabled && isCCPairsLoading) {
    return (
      <div className="flex justify-center items-center min-h-[400px]">
        <PageLoader />
      </div>
    );
  }

  if (vectorDbEnabled && (ccPairsError || !ccPairs)) {
    return (
      <ErrorCallout
        errorTitle={t("sets.fetchConnectorsFailed.title")}
        errorMsg={ccPairsError}
      />
    );
  }

  return (
    <>
      <CardSection>
        <DocumentSetCreationForm
          ccPairs={ccPairs ?? []}
          onClose={() => {
            refreshDocumentSets();
            navigation.go("/admin/documents/sets");
          }}
        />
      </CardSection>
    </>
  );
}

export default function Page() {
  const t = useTranslations("admin.documents");

  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={route.icon}
        title={t("sets.new.header.title")}
        divider
        cancel
      />
      <SettingsLayouts.Body>
        <Main />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
