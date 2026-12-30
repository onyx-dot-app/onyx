"use client";

import type { UsageExportTotals } from "@onyx-ai/shared/api";
import { useEffect, useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { useSettings } from "@/lib/settings/hooks";
import {
  type DateRange,
  InputSingleComboBox,
  Table,
  Text,
  type TableColumn,
} from "@opal/components";
import { SvgCpu } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { useSystemUsage } from "@/lib/usage/hooks";
import type { SystemUsageCategory } from "@/lib/usage/systemUsage";
import { formatCost, formatTokens } from "@/lib/utils";
import { LoadFailed } from "@/lib/common/components";
import UsageStats from "@/sections/usage/UsageStats";

const ALL_FILTER = "__all__";
const UNATTRIBUTED_CATEGORY = "unattributed";
const OTHER_CATEGORY = "other";
const IMAGE_SUMMARIZATION_FLOW = "image_summarization";
const CONTEXTUAL_RAG_DOC_SUMMARY_FLOW = "contextual_rag_doc_summary";
const CONTEXTUAL_RAG_CHUNK_CONTEXT_FLOW = "contextual_rag_chunk_context";

interface SystemUsageRow extends UsageExportTotals {
  category: string;
  total_tokens: number;
}

type SystemUsageTranslate = ReturnType<
  typeof useTranslations<"admin.systemUsage">
>;

function emptyTotals(): UsageExportTotals {
  return {
    input_tokens: 0,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_creation_tokens: 0,
    cost_cents: 0,
  };
}

function categoryLabel(category: string, t: SystemUsageTranslate): string {
  switch (category) {
    case IMAGE_SUMMARIZATION_FLOW:
      return t("categories.imageSummarization.label");
    case CONTEXTUAL_RAG_DOC_SUMMARY_FLOW:
      return t("categories.contextualRagDocumentSummary.label");
    case CONTEXTUAL_RAG_CHUNK_CONTEXT_FLOW:
      return t("categories.contextualRagChunkContext.label");
    case UNATTRIBUTED_CATEGORY:
      return t("categories.unattributed.label");
    case OTHER_CATEGORY:
      return t("categories.other.label");
    default:
      return category;
  }
}

function filterCategory(
  category: SystemUsageCategory,
  model: string,
  provider: string
): SystemUsageRow | null {
  const records = category.records.filter(
    (record) =>
      (model === ALL_FILTER || record.model === model) &&
      (provider === ALL_FILTER || record.provider === provider)
  );
  if (records.length === 0) return null;

  const totals = records.reduce(
    (sum, record) => ({
      input_tokens: sum.input_tokens + record.input_tokens,
      output_tokens: sum.output_tokens + record.output_tokens,
      cache_read_tokens: sum.cache_read_tokens + record.cache_read_tokens,
      cache_creation_tokens:
        sum.cache_creation_tokens + record.cache_creation_tokens,
      cost_cents: sum.cost_cents + record.cost_cents,
    }),
    emptyTotals()
  );
  return {
    category: category.category,
    ...totals,
    total_tokens: totals.input_tokens + totals.output_tokens,
  };
}

function buildColumns(t: SystemUsageTranslate): TableColumn<SystemUsageRow>[] {
  return [
    { kind: "qualifier", content: "icon", icon: () => SvgCpu },
    {
      kind: "data",
      field: "category",
      title: t("table.columns.category.header"),
      weight: 40,
      cell: (value) => (
        <Text font="main-ui-body" color="text-05">
          {categoryLabel(value, t)}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "cost_cents",
      title: t("table.columns.spend.header"),
      weight: 18,
      alignment: "right",
      cell: (value) => (
        <Text font="main-ui-action" color="text-05">
          {formatCost(value)}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "total_tokens",
      title: t("table.columns.tokens.header"),
      weight: 18,
      alignment: "right",
      cell: (value) => (
        <Text font="main-ui-action" color="text-05">
          {formatTokens(value)}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "input_tokens",
      title: t("table.columns.input.header"),
      weight: 12,
      alignment: "right",
      cell: (value) => (
        <Text font="main-ui-body" color="text-03">
          {formatTokens(value)}
        </Text>
      ),
    },
    {
      kind: "data",
      field: "output_tokens",
      title: t("table.columns.output.header"),
      weight: 12,
      alignment: "right",
      cell: (value) => (
        <Text font="main-ui-body" color="text-03">
          {formatTokens(value)}
        </Text>
      ),
    },
  ];
}

interface SystemUsagePanelProps {
  timeRange?: DateRange;
}

export default function SystemUsagePanel({ timeRange }: SystemUsagePanelProps) {
  const t = useTranslations("admin.systemUsage");
  const locale = useLocale();
  const { appName } = useSettings();
  const { usage, isLoading, error } = useSystemUsage(timeRange);
  const [model, setModel] = useState(ALL_FILTER);
  const [provider, setProvider] = useState(ALL_FILTER);
  const columns = useMemo(() => buildColumns(t), [t]);
  const records = useMemo(
    () => usage?.categories.flatMap((category) => category.records) ?? [],
    [usage]
  );
  const models = useMemo(
    () => Array.from(new Set(records.map((record) => record.model))).sort(),
    [records]
  );
  const providers = useMemo(
    () =>
      Array.from(
        new Set(records.map((record) => record.provider).filter(Boolean))
      ).sort(),
    [records]
  );
  useEffect(() => {
    if (usage && model !== ALL_FILTER && !models.includes(model)) {
      setModel(ALL_FILTER);
    }
  }, [usage, model, models]);
  useEffect(() => {
    if (usage && provider !== ALL_FILTER && !providers.includes(provider)) {
      setProvider(ALL_FILTER);
    }
  }, [usage, provider, providers]);
  const rows = useMemo(
    () =>
      (usage?.categories ?? []).flatMap((category) => {
        const row = filterCategory(category, model, provider);
        return row ? [row] : [];
      }),
    [usage, model, provider]
  );
  const totalCostCents = rows.reduce((sum, row) => sum + row.cost_cents, 0);
  const totalTokens = rows.reduce((sum, row) => sum + row.total_tokens, 0);
  const unattributedCostCents =
    rows.find((row) => row.category === UNATTRIBUTED_CATEGORY)?.cost_cents ?? 0;

  const header = (
    <Content
      font="heading-section"
      headingLevel={2}
      title={t("panel.title")}
      description={t("panel.description", { appName })}
    />
  );

  if (isLoading || error) {
    return (
      <Section alignItems="stretch" gap={3} height="fit">
        {header}
        {isLoading ? (
          <PageLoader />
        ) : (
          <LoadFailed item={t("panel.title")} fillPage={false} />
        )}
      </Section>
    );
  }

  return (
    <Section alignItems="stretch" gap={3} height="fit">
      {header}
      <Section alignItems="stretch" gap={4} height="fit">
        <UsageStats
          stats={[
            {
              label: t("summary.spend.label"),
              value: formatCost(totalCostCents, locale),
            },
            {
              label: t("summary.tokens.label"),
              value: formatTokens(totalTokens, locale),
            },
            {
              label: t("summary.unattributed.label"),
              value: formatCost(unattributedCostCents, locale),
            },
          ]}
        />

        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          wrap
          gap={2}
          height="fit"
        >
          {models.length > 0 && (
            <Section width={12} height="fit">
              <InputSingleComboBox
                readingAid
                value={model}
                onValueChange={setModel}
                placeholder={t("filters.allModels.label")}
                options={[
                  { value: ALL_FILTER, title: t("filters.allModels.label") },
                  ...models.map((option) => ({
                    value: option,
                    title: option,
                  })),
                ]}
              />
            </Section>
          )}
          {providers.length > 0 && (
            <Section width={12} height="fit">
              <InputSingleComboBox
                readingAid
                value={provider}
                onValueChange={setProvider}
                placeholder={t("filters.allProviders.label")}
                options={[
                  { value: ALL_FILTER, title: t("filters.allProviders.label") },
                  ...providers.map((option) => ({
                    value: option,
                    title: option,
                  })),
                ]}
              />
            </Section>
          )}
        </Section>

        <Table
          key={`${model}-${provider}`}
          items={rows}
          columns={columns}
          getRowId={(row) => row.category}
          initialSorting={[{ id: "cost_cents", desc: true }]}
          emptyState={
            <Text font="main-ui-body" color="text-03">
              {t("table.empty.description")}
            </Text>
          }
        />
      </Section>
    </Section>
  );
}
