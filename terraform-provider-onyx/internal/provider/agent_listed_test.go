package provider

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/hashicorp/terraform-plugin-framework/path"
	"github.com/hashicorp/terraform-plugin-framework/resource"
	"github.com/hashicorp/terraform-plugin-framework/tfsdk"
	"github.com/hashicorp/terraform-plugin-framework/types"
	"github.com/hashicorp/terraform-plugin-go/tftypes"
	tfresource "github.com/hashicorp/terraform-plugin-testing/helper/resource"
	"github.com/hashicorp/terraform-plugin-testing/terraform"
)

// fakeAgentServer holds one agent. Like Onyx after it removed unlisting, it
// has no listed route and always returns is_listed = true.
type fakeAgentServer struct {
	mu    sync.Mutex
	agent map[string]any
	calls []string
}

func newFakeAgentServer(t *testing.T) (*fakeAgentServer, string) {
	t.Helper()
	fake := &fakeAgentServer{}
	server := httptest.NewServer(fake)
	t.Cleanup(server.Close)
	return fake, server.URL
}

func (f *fakeAgentServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	var body map[string]any
	_ = json.NewDecoder(r.Body).Decode(&body)
	call := r.Method + " " + r.URL.Path
	if isPublic, ok := body["is_public"]; ok {
		call += fmt.Sprintf(" is_public=%v", isPublic)
	}
	f.calls = append(f.calls, call)
	w.Header().Set("Content-Type", "application/json")

	switch {
	case r.Method == http.MethodPost && r.URL.Path == "/persona",
		r.Method == http.MethodPatch && r.URL.Path == "/persona/1" && f.agent != nil:
		f.write(body)
	case r.Method == http.MethodGet && r.URL.Path == "/persona/1" && f.agent != nil:
	case r.Method == http.MethodDelete && r.URL.Path == "/persona/1" && f.agent != nil:
		f.agent = nil
		_, _ = w.Write([]byte(`null`))
		return
	default:
		w.WriteHeader(http.StatusNotFound)
		_, _ = w.Write([]byte(`{"error_code": "NOT_FOUND", "detail": "Not Found"}`))
		return
	}
	f.agent["is_listed"] = true
	_ = json.NewEncoder(w).Encode(f.agent)
}

func (f *fakeAgentServer) write(body map[string]any) {
	users := []any{}
	if ids, ok := body["users"].([]any); ok {
		for _, id := range ids {
			users = append(users, map[string]any{"id": id, "email": "user@example.com"})
		}
	}
	groups, _ := body["groups"].([]any)
	if groups == nil {
		groups = []any{}
	}
	f.agent = map[string]any{
		"id":                         1,
		"name":                       body["name"],
		"description":                body["description"],
		"system_prompt":              body["system_prompt"],
		"task_prompt":                body["task_prompt"],
		"is_public":                  body["is_public"],
		"datetime_aware":             body["datetime_aware"],
		"replace_base_system_prompt": body["replace_base_system_prompt"],
		"builtin_persona":            false,
		"installation_policy":        "AVAILABLE",
		"tools":                      []any{},
		"document_sets":              []any{},
		"labels":                     []any{},
		"starter_messages":           []any{},
		"users":                      users,
		"groups":                     groups,
	}
}

func (f *fakeAgentServer) resetCalls() {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = nil
}

// checkWrites compares the agent writes with want, and fails on any call to
// the listed route.
func (f *fakeAgentServer) checkWrites(want ...string) tfresource.TestCheckFunc {
	return func(*terraform.State) error {
		f.mu.Lock()
		defer f.mu.Unlock()
		var writes []string
		for _, call := range f.calls {
			if strings.HasSuffix(call, "/listed") || strings.Contains(call, "/listed ") {
				return fmt.Errorf("the provider called the removed listed route: %v", f.calls)
			}
			if !strings.HasPrefix(call, http.MethodGet) {
				writes = append(writes, call)
			}
		}
		if !slices.Equal(writes, want) {
			return fmt.Errorf("writes = %v, want %v", writes, want)
		}
		return nil
	}
}

func fakeAgentConfig(endpoint, attributes string) string {
	return fmt.Sprintf(`
provider "onyx" {
  endpoint   = %q
  api_key    = "on_test_key"
  api_prefix = ""
}

resource "onyx_agent" "test" {
  name = "unlisted"
%s
}
`, endpoint, attributes)
}

func TestAgentUnlistedIsCreatedPrivateInOneWrite(t *testing.T) {
	fake, endpoint := newFakeAgentServer(t)
	tfresource.UnitTest(t, tfresource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []tfresource.TestStep{{
			Config: fakeAgentConfig(endpoint, `  is_listed = false`),
			Check: tfresource.ComposeTestCheckFunc(
				fake.checkWrites("POST /persona is_public=false"),
				tfresource.TestCheckResourceAttr("onyx_agent.test", "is_public", "false"),
				tfresource.TestCheckResourceAttr("onyx_agent.test", "is_listed", "false"),
			),
		}},
	})
}

func TestAgentUnlistedIsMadePrivateInOneUpdate(t *testing.T) {
	fake, endpoint := newFakeAgentServer(t)
	tfresource.UnitTest(t, tfresource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []tfresource.TestStep{
			{
				Config: fakeAgentConfig(endpoint, ``),
				Check:  tfresource.TestCheckResourceAttr("onyx_agent.test", "is_public", "true"),
			},
			{
				PreConfig: fake.resetCalls,
				Config:    fakeAgentConfig(endpoint, `  is_listed = false`),
				Check: tfresource.ComposeTestCheckFunc(
					fake.checkWrites("PATCH /persona/1 is_public=false"),
					tfresource.TestCheckResourceAttr("onyx_agent.test", "is_public", "false"),
					tfresource.TestCheckResourceAttr("onyx_agent.test", "is_listed", "false"),
				),
			},
		},
	})
}

func TestAgentUnlistedConflictsWithPublic(t *testing.T) {
	fake, endpoint := newFakeAgentServer(t)
	tfresource.UnitTest(t, tfresource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []tfresource.TestStep{{
			Config: fakeAgentConfig(endpoint, `
  is_listed = false
  is_public = true`),
			ExpectError: regexp.MustCompile(`is_listed = false conflicts with is_public = true`),
		}},
	})
	if err := fake.checkWrites()(nil); err != nil {
		t.Error(err)
	}
}

func TestAgentUnlistedConflictsWithShares(t *testing.T) {
	fake, endpoint := newFakeAgentServer(t)
	tfresource.UnitTest(t, tfresource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []tfresource.TestStep{
			{
				Config: fakeAgentConfig(endpoint, `
  is_listed = false
  users     = ["0b7c7d38-2a4e-4b1c-9c3e-0d6f0e1a2b3c"]`),
				ExpectError: regexp.MustCompile(`(?s)is_listed = false conflicts with users and groups.*Remove\s+.is_listed.\s+or\s+remove\s+.users.\s+and\s+.groups.`),
			},
			{
				Config: fakeAgentConfig(endpoint, `
  is_listed = false
  is_public = false
  groups    = [3]`),
				ExpectError: regexp.MustCompile(`is_listed = false conflicts with users and groups`),
			},
		},
	})
	if err := fake.checkWrites()(nil); err != nil {
		t.Error(err)
	}
}

// is_listed = true and an unset is_listed change nothing, and the state keeps
// the configured value even though Onyx returns is_listed = true.
func TestAgentListedTrueOrUnsetHasNoEffect(t *testing.T) {
	fake, endpoint := newFakeAgentServer(t)
	tfresource.UnitTest(t, tfresource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []tfresource.TestStep{
			{
				Config: fakeAgentConfig(endpoint, ``),
				Check: tfresource.ComposeTestCheckFunc(
					fake.checkWrites("POST /persona is_public=true"),
					tfresource.TestCheckResourceAttr("onyx_agent.test", "is_public", "true"),
					tfresource.TestCheckNoResourceAttr("onyx_agent.test", "is_listed"),
				),
			},
			{
				ResourceName:      "onyx_agent.test",
				ImportState:       true,
				ImportStateVerify: true,
			},
			{
				PreConfig: fake.resetCalls,
				Config:    fakeAgentConfig(endpoint, `  is_listed = true`),
				Check: tfresource.ComposeTestCheckFunc(
					fake.checkWrites("PATCH /persona/1 is_public=true"),
					tfresource.TestCheckResourceAttr("onyx_agent.test", "is_public", "true"),
					tfresource.TestCheckResourceAttr("onyx_agent.test", "is_listed", "true"),
				),
			},
			{
				PreConfig: fake.resetCalls,
				Config:    fakeAgentConfig(endpoint, `  is_listed = true`),
				PlanOnly:  true,
			},
		},
	})
}

// agentValue builds an onyx_agent object. Attributes left out of values are
// null.
func agentValue(t *testing.T, values map[string]tftypes.Value) tftypes.Value {
	t.Helper()
	ctx := context.Background()
	var schemaResp resource.SchemaResponse
	(&agentResource{}).Schema(ctx, resource.SchemaRequest{}, &schemaResp)
	objectType, ok := schemaResp.Schema.Type().TerraformType(ctx).(tftypes.Object)
	if !ok {
		t.Fatal("the agent schema is not an object")
	}
	attributes := map[string]tftypes.Value{}
	for name, attributeType := range objectType.AttributeTypes {
		attributes[name] = tftypes.NewValue(attributeType, nil)
	}
	for name, value := range values {
		attributes[name] = value
	}
	return tftypes.NewValue(objectType, attributes)
}

func TestAgentModifyPlanIsPublicAndRemovalWarning(t *testing.T) {
	ctx := context.Background()
	var schemaResp resource.SchemaResponse
	(&agentResource{}).Schema(ctx, resource.SchemaRequest{}, &schemaResp)
	agentSchema := schemaResp.Schema
	name := map[string]tftypes.Value{"name": tftypes.NewValue(tftypes.String, "unlisted")}
	with := func(extra map[string]tftypes.Value) map[string]tftypes.Value {
		values := map[string]tftypes.Value{"id": tftypes.NewValue(tftypes.String, "1")}
		for key, value := range name {
			values[key] = value
		}
		for key, value := range extra {
			values[key] = value
		}
		return values
	}

	cases := []struct {
		name        string
		config      map[string]tftypes.Value
		state       map[string]tftypes.Value
		wantPublic  types.Bool
		wantListed  types.Bool
		wantWarning bool
	}{
		{
			name:       "is_public defaults to true",
			config:     name,
			wantPublic: types.BoolValue(true),
			wantListed: types.BoolNull(),
		},
		{
			name:       "is_listed = false makes is_public default to false",
			config:     with(map[string]tftypes.Value{"is_listed": boolValue(false)}),
			wantPublic: types.BoolValue(false),
			wantListed: types.BoolValue(false),
		},
		{
			name:   "a 0.3 state that stored is_public = true, planned without a refresh",
			config: with(map[string]tftypes.Value{"is_listed": boolValue(false)}),
			state: with(map[string]tftypes.Value{
				"is_listed": boolValue(false), "is_public": boolValue(true),
			}),
			wantPublic: types.BoolValue(false),
			wantListed: types.BoolValue(false),
		},
		{
			name:   "a 0.3 state that stored is_listed = true for an unset attribute",
			config: name,
			state: with(map[string]tftypes.Value{
				"is_listed": boolValue(true), "is_public": boolValue(true),
			}),
			wantPublic: types.BoolValue(true),
			wantListed: types.BoolValue(true),
		},
		{
			name:   "removing is_listed = false makes the agent public",
			config: name,
			state: with(map[string]tftypes.Value{
				"is_listed": boolValue(false), "is_public": boolValue(false),
			}),
			wantPublic:  types.BoolValue(true),
			wantListed:  types.BoolNull(),
			wantWarning: true,
		},
		{
			name:   "changing is_listed = false to true makes the agent public",
			config: with(map[string]tftypes.Value{"is_listed": boolValue(true)}),
			state: with(map[string]tftypes.Value{
				"is_listed": boolValue(false), "is_public": boolValue(false),
			}),
			wantPublic:  types.BoolValue(true),
			wantListed:  types.BoolValue(true),
			wantWarning: true,
		},
		{
			name:   "replacing is_listed = false with is_public = false",
			config: with(map[string]tftypes.Value{"is_public": boolValue(false)}),
			state: with(map[string]tftypes.Value{
				"is_listed": boolValue(false), "is_public": boolValue(false),
			}),
			wantPublic: types.BoolValue(false),
			wantListed: types.BoolNull(),
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			state := tfsdk.State{Schema: agentSchema, Raw: tftypes.NewValue(agentSchema.Type().TerraformType(ctx), nil)}
			if tc.state != nil {
				state.Raw = agentValue(t, tc.state)
			}
			plan := tfsdk.Plan{Schema: agentSchema, Raw: agentValue(t, tc.config)}
			req := resource.ModifyPlanRequest{
				Config: tfsdk.Config{Schema: agentSchema, Raw: agentValue(t, tc.config)},
				State:  state,
				Plan:   plan,
			}
			resp := resource.ModifyPlanResponse{Plan: plan}
			(&agentResource{}).ModifyPlan(ctx, req, &resp)
			if resp.Diagnostics.HasError() {
				t.Fatal(resp.Diagnostics)
			}
			var gotPublic, gotListed types.Bool
			resp.Plan.GetAttribute(ctx, path.Root("is_public"), &gotPublic)
			resp.Plan.GetAttribute(ctx, path.Root("is_listed"), &gotListed)
			if !gotPublic.Equal(tc.wantPublic) {
				t.Errorf("is_public = %v, want %v", gotPublic, tc.wantPublic)
			}
			if !gotListed.Equal(tc.wantListed) {
				t.Errorf("is_listed = %v, want %v", gotListed, tc.wantListed)
			}
			if got := resp.Diagnostics.WarningsCount() > 0; got != tc.wantWarning {
				t.Errorf("warning = %v, want %v: %v", got, tc.wantWarning, resp.Diagnostics)
			}
		})
	}
}

func boolValue(value bool) tftypes.Value {
	return tftypes.NewValue(tftypes.Bool, value)
}
