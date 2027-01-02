package provider

import (
	"context"

	"github.com/hashicorp/terraform-plugin-framework/datasource"
	"github.com/hashicorp/terraform-plugin-framework/datasource/schema"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/onyx-dot-app/onyx/terraform-provider-onyx/internal/client"
)

var (
	_ datasource.DataSource              = (*settingsDataSource)(nil)
	_ datasource.DataSourceWithConfigure = (*settingsDataSource)(nil)
)

// NewSettingsDataSource returns the onyx_settings data source.
func NewSettingsDataSource() datasource.DataSource {
	return &settingsDataSource{}
}

type settingsDataSource struct {
	client *client.Client
}

// settingsDataSourceModel mirrors the full Settings object, read-only.
type settingsDataSourceModel struct {
	CompanyName                       types.String  `tfsdk:"company_name"`
	CompanyDescription                types.String  `tfsdk:"company_description"`
	QueryHistoryType                  types.String  `tfsdk:"query_history_type"`
	CraftInstructions                 types.String  `tfsdk:"craft_instructions"`
	DefaultLanguage                   types.String  `tfsdk:"default_language"`
	ApplicationStatus                 types.String  `tfsdk:"application_status"`
	Tier                              types.String  `tfsdk:"tier"`
	MaximumChatRetentionDays          types.Float64 `tfsdk:"maximum_chat_retention_days"`
	ImageAnalysisMaxSizeMB            types.Int64   `tfsdk:"image_analysis_max_size_mb"`
	UserFileMaxUploadSizeMB           types.Int64   `tfsdk:"user_file_max_upload_size_mb"`
	FileTokenCountThresholdK          types.Int64   `tfsdk:"file_token_count_threshold_k"`
	SeatCount                         types.Int64   `tfsdk:"seat_count"`
	UsedSeats                         types.Int64   `tfsdk:"used_seats"`
	EmbeddingRateLimitRequests        types.Int64   `tfsdk:"embedding_rate_limit_requests"`
	EmbeddingRateLimitPeriodSeconds   types.Int64   `tfsdk:"embedding_rate_limit_period_seconds"`
	AnonymousUserEnabled              types.Bool    `tfsdk:"anonymous_user_enabled"`
	InviteOnlyEnabled                 types.Bool    `tfsdk:"invite_only_enabled"`
	DeepResearchEnabled               types.Bool    `tfsdk:"deep_research_enabled"`
	MultiModelChatEnabled             types.Bool    `tfsdk:"multi_model_chat_enabled"`
	SearchUIEnabled                   types.Bool    `tfsdk:"search_ui_enabled"`
	AutoDetectSearchFilters           types.Bool    `tfsdk:"auto_detect_search_filters"`
	TemperatureOverrideEnabled        types.Bool    `tfsdk:"temperature_override_enabled"`
	ReasoningOverrideEnabled          types.Bool    `tfsdk:"reasoning_override_enabled"`
	HideProviderGrouping              types.Bool    `tfsdk:"hide_provider_grouping"`
	LLMGatewayEnabled                 types.Bool    `tfsdk:"llm_gateway_enabled"`
	AutoScroll                        types.Bool    `tfsdk:"auto_scroll"`
	HideQueryHistoryFromAdminPanel    types.Bool    `tfsdk:"hide_query_history_from_admin_panel"`
	ImageExtractionAndAnalysisEnabled types.Bool    `tfsdk:"image_extraction_and_analysis_enabled"`
	UserKnowledgeEnabled              types.Bool    `tfsdk:"user_knowledge_enabled"`
	ShowExtraConnectors               types.Bool    `tfsdk:"show_extra_connectors"`
	DisableDefaultAssistant           types.Bool    `tfsdk:"disable_default_assistant"`
	CraftDefaultEnabled               types.Bool    `tfsdk:"craft_default_enabled"`
	OpenSearchIndexingEnabled         types.Bool    `tfsdk:"opensearch_indexing_enabled"`
	EEFeaturesEnabled                 types.Bool    `tfsdk:"ee_features_enabled"`
	GPUEnabled                        types.Bool    `tfsdk:"gpu_enabled"`
}

func (d *settingsDataSource) Metadata(_ context.Context, req datasource.MetadataRequest, resp *datasource.MetadataResponse) {
	resp.TypeName = req.ProviderTypeName + "_settings"
}

func (d *settingsDataSource) Schema(_ context.Context, _ datasource.SchemaRequest, resp *datasource.SchemaResponse) {
	attrs := map[string]schema.Attribute{
		"maximum_chat_retention_days":  schema.Float64Attribute{Computed: true},
		"company_name":                 schema.StringAttribute{Computed: true},
		"company_description":          schema.StringAttribute{Computed: true},
		"anonymous_user_enabled":       schema.BoolAttribute{Computed: true},
		"invite_only_enabled":          schema.BoolAttribute{Computed: true},
		"deep_research_enabled":        schema.BoolAttribute{Computed: true},
		"multi_model_chat_enabled":     schema.BoolAttribute{Computed: true},
		"search_ui_enabled":            schema.BoolAttribute{Computed: true},
		"auto_detect_search_filters":   schema.BoolAttribute{Computed: true},
		"temperature_override_enabled": schema.BoolAttribute{Computed: true},
		"auto_scroll":                  schema.BoolAttribute{Computed: true},
		"reasoning_override_enabled":   schema.BoolAttribute{Computed: true},
		"hide_provider_grouping":       schema.BoolAttribute{Computed: true},
		"default_language": schema.StringAttribute{
			Computed:            true,
			MarkdownDescription: "Workspace UI language. Null before Onyx v5.0.0.",
		},
		"llm_gateway_enabled": schema.BoolAttribute{
			Computed:            true,
			MarkdownDescription: "Whether the LLM gateway is on. Null before Onyx v5.0.0.",
		},
		"embedding_rate_limit_requests": schema.Int64Attribute{
			Computed:            true,
			MarkdownDescription: "Indexing embedding request limit for each window. Null means no limit, or Onyx before v5.0.0.",
		},
		"embedding_rate_limit_period_seconds": schema.Int64Attribute{
			Computed:            true,
			MarkdownDescription: "Embedding rate limit window, in seconds. Null before Onyx v5.0.0.",
		},
		"query_history_type":                    schema.StringAttribute{Computed: true},
		"hide_query_history_from_admin_panel":   schema.BoolAttribute{Computed: true},
		"image_extraction_and_analysis_enabled": schema.BoolAttribute{Computed: true},
		"user_knowledge_enabled":                schema.BoolAttribute{Computed: true},
		"user_file_max_upload_size_mb":          schema.Int64Attribute{Computed: true},
		"file_token_count_threshold_k":          schema.Int64Attribute{Computed: true},
		"show_extra_connectors":                 schema.BoolAttribute{Computed: true},
		"disable_default_assistant":             schema.BoolAttribute{Computed: true},
		"opensearch_indexing_enabled":           schema.BoolAttribute{Computed: true},
		"application_status":                    schema.StringAttribute{Computed: true},
		"tier":                                  schema.StringAttribute{Computed: true},
		"ee_features_enabled":                   schema.BoolAttribute{Computed: true},
		"gpu_enabled":                           schema.BoolAttribute{Computed: true},
		"seat_count":                            schema.Int64Attribute{Computed: true},
		"used_seats":                            schema.Int64Attribute{Computed: true},
		"craft_default_enabled": schema.BoolAttribute{
			Computed:            true,
			DeprecationMessage:  craftRemovedDeprecation + " The value is always null.",
			MarkdownDescription: "Deprecated: " + craftRemovedDeprecation + " Always null.",
		},
		"craft_instructions": schema.StringAttribute{
			Computed:            true,
			DeprecationMessage:  craftRemovedDeprecation + " The value is always null.",
			MarkdownDescription: "Deprecated: " + craftRemovedDeprecation + " Always null.",
		},
		"image_analysis_max_size_mb": schema.Int64Attribute{
			Computed:            true,
			DeprecationMessage:  "Onyx no longer has this setting. The value is always null.",
			MarkdownDescription: "Deprecated: Onyx no longer has this setting. Always null.",
		},
	}
	resp.Schema = schema.Schema{
		MarkdownDescription: "The current Onyx workspace settings, read-only. Useful for referencing " +
			"settings (e.g. the license `tier`) without managing them.",
		Attributes: attrs,
	}
}

func (d *settingsDataSource) Configure(_ context.Context, req datasource.ConfigureRequest, resp *datasource.ConfigureResponse) {
	d.client = clientFromDataSourceConfigure(req, resp)
}

func (d *settingsDataSource) Read(ctx context.Context, _ datasource.ReadRequest, resp *datasource.ReadResponse) {
	server, err := d.client.GetSettings(ctx)
	if err != nil {
		resp.Diagnostics.AddError("Failed to read Onyx settings", err.Error())
		return
	}

	model := settingsDataSourceModel{
		MaximumChatRetentionDays:          types.Float64PointerValue(server.MaximumChatRetentionDays),
		CompanyName:                       types.StringPointerValue(server.CompanyName),
		CompanyDescription:                types.StringPointerValue(server.CompanyDescription),
		AnonymousUserEnabled:              types.BoolPointerValue(server.AnonymousUserEnabled),
		InviteOnlyEnabled:                 types.BoolValue(server.InviteOnlyEnabled),
		DeepResearchEnabled:               types.BoolPointerValue(server.DeepResearchEnabled),
		MultiModelChatEnabled:             types.BoolPointerValue(server.MultiModelChatEnabled),
		SearchUIEnabled:                   types.BoolPointerValue(server.SearchUIEnabled),
		AutoDetectSearchFilters:           types.BoolPointerValue(server.AutoDetectSearchFilters),
		TemperatureOverrideEnabled:        types.BoolPointerValue(server.TemperatureOverrideEnabled),
		AutoScroll:                        types.BoolPointerValue(server.AutoScroll),
		ReasoningOverrideEnabled:          types.BoolPointerValue(server.ReasoningOverrideEnabled),
		HideProviderGrouping:              types.BoolPointerValue(server.HideProviderGrouping),
		DefaultLanguage:                   types.StringPointerValue(server.DefaultLanguage),
		LLMGatewayEnabled:                 types.BoolPointerValue(server.LLMGatewayEnabled),
		EmbeddingRateLimitRequests:        types.Int64PointerValue(server.EmbeddingRateLimitRequests),
		EmbeddingRateLimitPeriodSeconds:   types.Int64PointerValue(server.EmbeddingRateLimitPeriodSeconds),
		QueryHistoryType:                  types.StringPointerValue(server.QueryHistoryType),
		HideQueryHistoryFromAdminPanel:    types.BoolValue(server.HideQueryHistoryFromAdminPanel),
		ImageExtractionAndAnalysisEnabled: types.BoolPointerValue(server.ImageExtractionAndAnalysisEnabled),
		ImageAnalysisMaxSizeMB:            types.Int64Null(),
		UserKnowledgeEnabled:              types.BoolPointerValue(server.UserKnowledgeEnabled),
		UserFileMaxUploadSizeMB:           types.Int64PointerValue(server.UserFileMaxUploadSizeMB),
		FileTokenCountThresholdK:          types.Int64PointerValue(server.FileTokenCountThresholdK),
		ShowExtraConnectors:               types.BoolPointerValue(server.ShowExtraConnectors),
		DisableDefaultAssistant:           types.BoolPointerValue(server.DisableDefaultAssistant),
		CraftDefaultEnabled:               types.BoolNull(),
		CraftInstructions:                 types.StringNull(),
		OpenSearchIndexingEnabled:         types.BoolValue(server.OpenSearchIndexingEnabled),
		ApplicationStatus:                 types.StringValue(server.ApplicationStatus),
		Tier:                              types.StringValue(server.Tier),
		EEFeaturesEnabled:                 types.BoolValue(server.EEFeaturesEnabled),
		GPUEnabled:                        types.BoolPointerValue(server.GPUEnabled),
		SeatCount:                         types.Int64PointerValue(server.SeatCount),
		UsedSeats:                         types.Int64PointerValue(server.UsedSeats),
	}
	resp.Diagnostics.Append(resp.State.Set(ctx, model)...)
}
