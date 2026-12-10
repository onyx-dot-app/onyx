import type { useTranslations } from "next-intl";
import type { IconFunctionComponent, RichStr } from "@opal/types";

export type WebSearchTranslate = ReturnType<
  typeof useTranslations<"admin.webSearch">
>;
export type WebSearchMessageKey = Parameters<WebSearchTranslate>[0];

export type WebSearchProviderType =
  | "google_pse"
  | "serper"
  | "exa"
  | "searxng"
  | "brave"
  | "tavily"
  | "firecrawl"
  | "parallel"
  | "tinyfish";

export type WebContentProviderType =
  | "firecrawl"
  | "onyx_web_crawler"
  | "exa"
  | "tavily"
  | "tinyfish"
  | (string & {});

/** Which web-search provider category we are configuring. */
export type WebProviderCategory = "search" | "content";

export type SearchProviderConfig = Record<string, string> | null | undefined;

export type SearchProviderLike =
  | { masked_api_key: string | null; config: SearchProviderConfig }
  | null
  | undefined;

export type ContentProviderConfig = Record<string, string> | null | undefined;

export type ContentProviderLike =
  | { masked_api_key: string | null; config: ContentProviderConfig }
  | null
  | undefined;

export interface WebSearchProviderView {
  id: number;
  name: string;
  provider_type: WebSearchProviderType;
  is_active: boolean;
  config: Record<string, string> | null;
  masked_api_key: string | null;
}

export interface WebContentProviderView {
  id: number;
  name: string;
  provider_type: WebContentProviderType;
  is_active: boolean;
  config: Record<string, string> | null;
  masked_api_key: string | null;
}

export interface DisconnectTargetState {
  id: number;
  label: string;
  category: "search" | "content";
  providerType: string;
}

export type ProviderTestPayload = {
  provider_type: string;
  api_key: string | null;
  use_stored_key: boolean;
  config: Record<string, string>;
};

export type ProviderUpsertPayload = {
  id: number | null;
  name: string;
  provider_type: string;
  api_key: string | null;
  api_key_changed: boolean;
  config: Record<string, string>;
  activate: boolean;
};

// ── Config field spec ─────────────────────────────────────────────────────────

export interface ConfigFieldSpec {
  title: string;
  placeholder: string;
  subDescription?: string | RichStr;
  defaultValue?: string;
}

export interface SearchProviderDetail {
  label: string;
  subtitle: string;
  logo?: IconFunctionComponent;
  apiKeyUrl?: string;
}

export interface ContentProviderDetail {
  label: string;
  subtitleKey: WebSearchMessageKey;
  logo?: IconFunctionComponent;
}
