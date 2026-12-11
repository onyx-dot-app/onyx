package provider

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"slices"
	"testing"

	"github.com/hashicorp/terraform-plugin-framework/attr"
	"github.com/hashicorp/terraform-plugin-framework/diag"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/onyx-dot-app/onyx/terraform-provider-onyx/internal/client"
)

// followUpCallsWith runs applyFollowUps for a new shared MCP integration and
// returns the requests in order.
func followUpCallsWith(t *testing.T, credentials map[string]string, serverChanged bool) []string {
	t.Helper()
	var calls []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls = append(calls, r.Method+" "+r.URL.Path)
		w.Header().Set("Content-Type", "application/json")
		body, _ := json.Marshal(map[string]any{
			"id": 7, "name": "tickets", "kind": "mcp",
			"installation_policy": "AVAILABLE", "auth_mode": "shared",
			"config": map[string]any{"shape": "mcp_server"},
		})
		_, _ = w.Write(body)
	}))
	t.Cleanup(server.Close)
	r := &integrationResource{client: client.NewClient(client.Config{ServerURL: server.URL, APIKey: "on_test_key"})}
	plan := integrationResourceModel{InstallationPolicy: types.StringNull()}
	remote := &client.Integration{ID: 7, Kind: "mcp", InstallationPolicy: "AVAILABLE"}
	var diags diag.Diagnostics
	r.applyFollowUps(context.Background(), 7, plan, remote, credentials, serverChanged, &fakePrivateState{}, &diags)
	if diags.HasError() {
		t.Fatalf("applyFollowUps: %v", diags)
	}
	return calls
}

func TestApplyFollowUpsSavesCredentialsThenRefreshesActions(t *testing.T) {
	calls := followUpCallsWith(t, map[string]string{"api_key": "k"}, false)
	want := []string{
		"PUT /admin/integrations/7/organization-connection",
		"POST /admin/integrations/7/actions/refresh",
		"GET /admin/integrations/7",
	}
	if !slices.Equal(calls, want) {
		t.Fatalf("calls = %v, want %v", calls, want)
	}
}

func TestApplyFollowUpsRefreshesActionsAfterServerChange(t *testing.T) {
	calls := followUpCallsWith(t, nil, true)
	want := []string{
		"POST /admin/integrations/7/actions/refresh",
		"GET /admin/integrations/7",
	}
	if !slices.Equal(calls, want) {
		t.Fatalf("calls = %v, want %v", calls, want)
	}
}

func TestApplyFollowUpsSkipsRefreshWithoutCredentialsOrServerChange(t *testing.T) {
	calls := followUpCallsWith(t, nil, false)
	if slices.Contains(calls, "POST /admin/integrations/7/actions/refresh") {
		t.Fatalf("calls = %v, want no action refresh", calls)
	}
}

func TestUpdateSendsCredentialsForANewVersionOrAChangedConnectionWithoutAWorkingConnection(t *testing.T) {
	base := integrationResourceModel{
		ServerURL:                        types.StringValue("https://mcp.example.com/mcp"),
		OpenAPIDocument:                  types.StringNull(),
		HeaderTemplate:                   types.MapNull(types.StringType),
		AuthMode:                         types.StringValue("none"),
		AuthMethod:                       types.StringNull(),
		OrganizationCredentialsWOVersion: types.Int64Value(1),
	}
	newVersion := base
	newVersion.OrganizationCredentialsWOVersion = types.Int64Value(2)
	newURL := base
	newURL.ServerURL = types.StringValue("https://mcp2.example.com/mcp")
	newDocument := base
	newDocument.OpenAPIDocument = types.StringValue(`{"openapi":"3.0.0"}`)
	newHeaders := base
	newHeaders.HeaderTemplate = types.MapValueMust(types.StringType, map[string]attr.Value{
		"X-Secret": types.StringValue("{secret}"),
	})
	newSignIn := base
	newSignIn.AuthMode = types.StringValue("shared")
	serverURL := "https://mcp.example.com/mcp"
	status := func(state string) *client.Integration {
		return &client.Integration{
			AuthMode:           "none",
			Config:             client.IntegrationConfig{Shape: client.IntegrationShapeMCPServer, ServerURL: &serverURL},
			OrganizationStatus: &client.IntegrationStatus{State: state},
		}
	}
	connected := status("connected")
	cases := []struct {
		name    string
		plan    integrationResourceModel
		before  *client.Integration
		after   *client.Integration
		pending bool
		want    bool
	}{
		{"a new credentials version", newVersion, status("needs_reconnect"), status("needs_reconnect"), false, true},
		{"a new server URL that needs reconnect", newURL, connected, status("needs_reconnect"), false, true},
		{"a new server URL with no connection yet", newURL, &client.Integration{}, status("not_set_up"), false, true},
		{"a new OpenAPI document that needs reconnect", newDocument, connected, status("needs_reconnect"), false, true},
		{"a new OpenAPI document that keeps the connection", newDocument, connected, connected, false, false},
		{"a new header field that needs reconnect", newHeaders, connected, status("needs_reconnect"), false, true},
		{"a header edit of a key rejected before", newHeaders, status("needs_reconnect"), status("needs_reconnect"), false, false},
		{"a retry of credentials that an earlier apply could not save", base, status("needs_reconnect"), status("needs_reconnect"), true, true},
		{"a retry after an admin reconnected", base, connected, connected, true, false},
		{"an OpenAPI edit after an admin changed the document and the key", newDocument, status("needs_reconnect"), status("needs_reconnect"), false, false},
		{"a new shared sign-in with no connection yet", newSignIn, status("not_set_up"), status("not_set_up"), false, true},
		{"an unrelated update of a rejected key", base, status("needs_reconnect"), status("needs_reconnect"), false, false},
		{"a new server URL with no shared sign-in", newURL, &client.Integration{}, &client.Integration{}, false, false},
	}
	for _, c := range cases {
		if got := sendsOrganizationCredentials(c.plan, base, c.before, c.after, c.pending); got != c.want {
			t.Errorf("%s: sends = %v, want %v", c.name, got, c.want)
		}
	}
}

func TestRestrictAccessHidesBeforeTheUpdate(t *testing.T) {
	var calls []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls = append(calls, r.Method+" "+r.URL.Path)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"id": 7, "kind": "mcp", "installation_policy": "AVAILABLE"}`))
	}))
	t.Cleanup(server.Close)
	r := &integrationResource{client: client.NewClient(client.Config{ServerURL: server.URL, APIKey: "on_test_key"})}
	hidden := integrationResourceModel{InstallationPolicy: types.StringValue("NOT_AVAILABLE")}
	shown := integrationResourceModel{InstallationPolicy: types.StringValue("AVAILABLE")}

	cases := []struct {
		name    string
		plan    integrationResourceModel
		current *client.Integration
		want    []string
	}{
		{"made not available", hidden, &client.Integration{InstallationPolicy: "AVAILABLE"},
			[]string{"PUT /admin/integrations/7/installation-policy"}},
		{"already not available", hidden, &client.Integration{InstallationPolicy: "NOT_AVAILABLE"}, nil},
		{"made available", shown, &client.Integration{InstallationPolicy: "NOT_AVAILABLE"}, nil},
	}
	for _, c := range cases {
		calls = nil
		var diags diag.Diagnostics
		if !r.restrictAccess(context.Background(), 7, c.plan, c.current, &diags) || diags.HasError() {
			t.Fatalf("%s: restrictAccess: %v", c.name, diags)
		}
		if !slices.Equal(calls, c.want) {
			t.Errorf("%s: calls = %v, want %v", c.name, calls, c.want)
		}
	}
}

func TestCreateKeepsAnIntegrationMeantToBeNotAvailablePrivate(t *testing.T) {
	cases := []struct {
		policy string
		want   bool
	}{
		{"AVAILABLE", true},
		{"REQUIRED", true},
		{"NOT_AVAILABLE", false},
	}
	for _, c := range cases {
		plan := integrationResourceModel{InstallationPolicy: types.StringValue(c.policy)}
		if got := createsForOrganization(plan); got != c.want {
			t.Errorf("%s: for organization = %v, want %v", c.policy, got, c.want)
		}
	}
}

func TestCreateGivesAnUnsetInstallSettingTheDefault(t *testing.T) {
	for _, policy := range []types.String{types.StringNull(), types.StringUnknown()} {
		plan := withDefaultInstallationPolicy(integrationResourceModel{InstallationPolicy: policy})
		if got := plan.InstallationPolicy.ValueString(); got != "AVAILABLE" {
			t.Errorf("%v: install setting = %q, want AVAILABLE", policy, got)
		}
	}
	plan := withDefaultInstallationPolicy(integrationResourceModel{InstallationPolicy: types.StringValue("REQUIRED")})
	if got := plan.InstallationPolicy.ValueString(); got != "REQUIRED" {
		t.Errorf("install setting = %q, want REQUIRED", got)
	}
}
