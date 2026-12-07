import type en from "@/i18n/messages/en.json";
import type { RuntimeLocale } from "@/i18n/config";

declare module "next-intl" {
  interface AppConfig {
    Locale: RuntimeLocale;
    Messages: typeof en;
  }
}
