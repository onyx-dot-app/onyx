package provider

import (
	"context"
	"testing"

	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/types"

	"github.com/onyx-dot-app/onyx/terraform-provider-onyx/internal/client"
)

// available_in_craft is deprecated: a refresh keeps the configured value, and
// an import gets the schema default so its first plan shows no change.
func TestApplyRemoteMCPServerKeepsDeprecatedCraftAvailability(t *testing.T) {
	remote := &client.MCPServer{ID: 3, Name: "weather", ServerURL: "https://mcp.example.com/mcp"}
	for name, tc := range map[string]struct{ current, want types.Bool }{
		"configured true": {types.BoolValue(true), types.BoolValue(true)},
		"import":          {types.BoolNull(), types.BoolValue(false)},
	} {
		t.Run(name, func(t *testing.T) {
			model := mcpServerResourceModel{
				AvailableInCraft:    tc.current,
				Groups:              types.SetNull(types.Int64Type),
				Users:               types.SetNull(types.StringType),
				AuthTemplateHeaders: types.MapNull(types.StringType),
			}
			var diags diag.Diagnostics
			applyRemoteMCPServer(context.Background(), &model, remote, &diags)
			if diags.HasError() {
				t.Fatal(diags)
			}
			if !model.AvailableInCraft.Equal(tc.want) {
				t.Errorf("available_in_craft = %v, want %v", model.AvailableInCraft, tc.want)
			}
		})
	}
}
