package client

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
)

// ModelConfigurationUpsert mirrors ModelConfigurationUpsertRequest
// (backend/onyx/server/manage/llm/models.py). IsEnabled: the admin enabled the
// model on the provider, so pickers show it. It is sent as is_enabled and as
// the deprecated is_visible (see MarshalJSON).
type ModelConfigurationUpsert struct {
	Name               string  `json:"name"`
	IsEnabled          bool    `json:"is_enabled"`
	MaxInputTokens     *int64  `json:"max_input_tokens"`
	SupportsImageInput *bool   `json:"supports_image_input"`
	SupportsReasoning  *bool   `json:"supports_reasoning"`
	// The name the model shows. Omitted when unset: Onyx then keeps the saved
	// name, or gives a new model its starter name.
	DisplayName *string `json:"display_name,omitempty"`
	// Omitted when unset: Onyx then keeps the stored value.
	ReasoningEffortMax     *string  `json:"reasoning_effort_max,omitempty"`
	ReasoningEffortDefault *string  `json:"reasoning_effort_default,omitempty"`
	TemperatureDefault     *float64 `json:"temperature_default,omitempty"`
}

// MarshalJSON also sends is_enabled as is_visible, the only name that older
// Onyx reads. Newer Onyx reads is_enabled; the values are equal.
func (m ModelConfigurationUpsert) MarshalJSON() ([]byte, error) {
	type plain ModelConfigurationUpsert
	return json.Marshal(struct {
		plain
		IsVisible bool `json:"is_visible"`
	}{plain(m), m.IsEnabled})
}

// ModelConfigurationView mirrors ModelConfigurationView. Only fields the
// provider consumes are declared; extra response fields are ignored.
type ModelConfigurationView struct {
	Name               string  `json:"name"`
	ID                 *int64  `json:"id"`
	MaxInputTokens     *int64  `json:"max_input_tokens"`
	DisplayName        *string `json:"display_name"`
	IsEnabled          bool    `json:"is_enabled"`
	SupportsImageInput bool    `json:"supports_image_input"`
	SupportsReasoning  bool    `json:"supports_reasoning"`

	ReasoningEffortMax     *string  `json:"reasoning_effort_max"`
	ReasoningEffortDefault *string  `json:"reasoning_effort_default"`
	TemperatureDefault     *float64 `json:"temperature_default"`
}

// UnmarshalJSON reads is_enabled, else the deprecated is_visible, the only
// name that older Onyx sends.
func (v *ModelConfigurationView) UnmarshalJSON(data []byte) error {
	type plain ModelConfigurationView
	var raw struct {
		plain
		IsEnabled *bool `json:"is_enabled"`
		IsVisible *bool `json:"is_visible"`
	}
	if err := json.Unmarshal(data, &raw); err != nil {
		return err
	}
	*v = ModelConfigurationView(raw.plain)
	switch {
	case raw.IsEnabled != nil:
		v.IsEnabled = *raw.IsEnabled
	case raw.IsVisible != nil:
		v.IsEnabled = *raw.IsVisible
	}
	return nil
}

// LLMProviderUpsertRequest mirrors the backend model. No omitempty: the PUT
// is a full replace and must assert complete desired state.
type LLMProviderUpsertRequest struct {
	Groups              []int64                    `json:"groups"`
	Agents              []int64                    `json:"personas"`
	ModelConfigurations []ModelConfigurationUpsert `json:"model_configurations"`
	Provider            string                     `json:"provider"`
	ID                  *int64                     `json:"id"`
	Name                *string                    `json:"name"`
	APIKey              *string                    `json:"api_key"`
	APIBase             *string                    `json:"api_base"`
	APIVersion          *string                    `json:"api_version"`
	CustomConfig        map[string]string          `json:"custom_config"`
	DeploymentName      *string                    `json:"deployment_name"`
	IsPublic            bool                       `json:"is_public"`
	IsAutoMode          bool                       `json:"is_auto_mode"`
	APIKeyChanged       bool                       `json:"api_key_changed"`
	CustomConfigChanged bool                       `json:"custom_config_changed"`
}

// LLMProviderView mirrors LLMProviderView. api_key and custom_config values
// are MASKED in responses — they must never be written back to the API.
type LLMProviderView struct {
	ID                  int64                    `json:"id"`
	Name                *string                  `json:"name"`
	Provider            string                   `json:"provider"`
	APIKey              *string                  `json:"api_key"`
	APIBase             *string                  `json:"api_base"`
	APIVersion          *string                  `json:"api_version"`
	CustomConfig        map[string]string        `json:"custom_config"`
	IsPublic            bool                     `json:"is_public"`
	IsAutoMode          bool                     `json:"is_auto_mode"`
	Groups              []int64                  `json:"groups"`
	Agents              []int64                  `json:"personas"`
	DeploymentName      *string                  `json:"deployment_name"`
	ModelConfigurations []ModelConfigurationView `json:"model_configurations"`
}

// DefaultModel mirrors DefaultModel: the global default (provider, model) pair.
type DefaultModel struct {
	ProviderID int64  `json:"provider_id"`
	ModelName  string `json:"model_name"`
}

// LLMProviderList mirrors LLMProviderResponse[LLMProviderView].
type LLMProviderList struct {
	Providers         []LLMProviderView `json:"providers"`
	DefaultText       *DefaultModel     `json:"default_text"`
	DefaultVision     *DefaultModel     `json:"default_vision"`
	DefaultChatNaming *DefaultModel     `json:"default_chat_naming"`
	// Onyx v5.0.0 and later.
	DefaultSearchSelection *DefaultModel `json:"default_search_selection"`
}

// UpsertLLMProvider creates (isCreation=true) or updates an LLM provider.
// Updates must carry the provider id in req.ID.
func (c *Client) UpsertLLMProvider(ctx context.Context, req LLMProviderUpsertRequest, isCreation bool) (*LLMProviderView, error) {
	if req.Groups == nil {
		req.Groups = []int64{}
	}
	if req.Agents == nil {
		req.Agents = []int64{}
	}
	if req.ModelConfigurations == nil {
		req.ModelConfigurations = []ModelConfigurationUpsert{}
	}
	var view LLMProviderView
	path := fmt.Sprintf("/admin/llm/provider?is_creation=%t", isCreation)
	if err := c.doJSON(ctx, http.MethodPut, path, req, &view); err != nil {
		return nil, err
	}
	return &view, nil
}

// ListLLMProviders returns all providers plus the global defaults.
// include_image_gen=true, or image-gen providers read as deleted.
func (c *Client) ListLLMProviders(ctx context.Context) (*LLMProviderList, error) {
	var list LLMProviderList
	if err := c.doJSON(ctx, http.MethodGet, "/admin/llm/provider?include_image_gen=true", nil, &list); err != nil {
		return nil, err
	}
	return &list, nil
}

// GetLLMProvider reads one provider, image-generation ones included. A
// missing provider answers 404.
func (c *Client) GetLLMProvider(ctx context.Context, id int64) (*LLMProviderView, error) {
	var view LLMProviderView
	if err := c.doJSON(ctx, http.MethodGet, fmt.Sprintf("/admin/llm/provider/%d", id), nil, &view); err != nil {
		return nil, err
	}
	return &view, nil
}

// DeleteLLMProvider deletes a provider. force allows deleting the provider
// that currently holds the global default model.
func (c *Client) DeleteLLMProvider(ctx context.Context, id int64, force bool) error {
	path := fmt.Sprintf("/admin/llm/provider/%d?force=%t", id, force)
	return c.doJSON(ctx, http.MethodDelete, path, nil, nil)
}

// SetDefaultLLMModel sets the global default text model.
func (c *Client) SetDefaultLLMModel(ctx context.Context, req DefaultModel) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/llm/default", req, nil)
}

// SetDefaultVisionModel sets the global default vision model.
func (c *Client) SetDefaultVisionModel(ctx context.Context, req DefaultModel) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/llm/default-vision", req, nil)
}

// SetDefaultChatNamingModel sets the dedicated chat auto-naming model.
func (c *Client) SetDefaultChatNamingModel(ctx context.Context, req DefaultModel) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/llm/default-chat-naming", req, nil)
}

// ClearDefaultChatNamingModel clears the chat auto-naming model. Text and
// vision defaults have no equivalent unset endpoint.
func (c *Client) ClearDefaultChatNamingModel(ctx context.Context) error {
	return c.doJSON(ctx, http.MethodDelete, "/admin/llm/default-chat-naming", nil, nil)
}

// SetDefaultSearchSelectionModel sets the model that selects search results.
// Onyx v5.0.0 and later.
func (c *Client) SetDefaultSearchSelectionModel(ctx context.Context, req DefaultModel) error {
	return c.doJSON(ctx, http.MethodPost, "/admin/llm/default-search-selection", req, nil)
}

// ClearDefaultSearchSelectionModel clears the search selection default. The
// session's model then selects search results.
func (c *Client) ClearDefaultSearchSelectionModel(ctx context.Context) error {
	return c.doJSON(ctx, http.MethodDelete, "/admin/llm/default-search-selection", nil, nil)
}
