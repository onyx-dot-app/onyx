import { fetchStandardSettingsSS } from "@/lib/settings/svcSS";
import EEFeatureRedirect from "@/app/ee/EEFeatureRedirect";

export default async function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  try {
    const settings = await fetchStandardSettingsSS();
    if (settings) {
      if (settings.ee_features_enabled === false) {
        if (settings.application_status === "gated_access") {
          return children;
        }

        return <EEFeatureRedirect />;
      }
    }
  } catch (error) {
    console.error("Failed to fetch settings for EE check:", error);
  }

  return children;
}
