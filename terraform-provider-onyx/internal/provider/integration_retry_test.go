package provider

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/hashicorp/terraform-plugin-testing/helper/resource"
	"github.com/hashicorp/terraform-plugin-testing/terraform"
)

type fakeIntegrationServer struct {
	mu          sync.Mutex
	integration map[string]any
	failSave    bool
	failState   bool
	saves       int
	refreshes   int
	calls       []string
}

func (f *fakeIntegrationServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	path := strings.TrimPrefix(r.URL.Path, "/api")
	var body map[string]any
	_ = json.NewDecoder(r.Body).Decode(&body)
	call := r.Method + " " + path
	if state, ok := body["state"]; ok {
		call += fmt.Sprintf(" state=%v", state)
	}
	f.calls = append(f.calls, call)
	w.Header().Set("Content-Type", "application/json")
	switch {
	case r.Method == http.MethodPost && path == "/admin/integrations":
		state, ok := body["state"]
		if !ok {
			state = "available"
		}
		f.integration = map[string]any{
			"id": 1, "kind": "mcp", "state": state,
			"name": body["name"], "auth_mode": body["auth_mode"], "auth_method": body["auth_method"],
			"header_template": body["header_template"], "config": body["config"],
			"organization_status": map[string]any{"state": "not_set_up"},
		}
	case r.Method == http.MethodPatch && path == "/admin/integrations/1":
		if config, ok := body["config"].(map[string]any); ok {
			old, _ := f.integration["config"].(map[string]any)
			if old["server_url"] != config["server_url"] {
				f.integration["organization_status"] = map[string]any{"state": "needs_reconnect"}
			}
		}
		for key, value := range body {
			f.integration[key] = value
		}
	case r.Method == http.MethodPut && path == "/admin/integrations/1/organization-connection":
		if f.failSave {
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"error_code": "BAD_GATEWAY", "detail": "unavailable"}`))
			return
		}
		f.saves++
		f.integration["organization_status"] = map[string]any{"state": "connected"}
		_, _ = w.Write([]byte(`null`))
		return
	case r.Method == http.MethodPut && path == "/admin/integrations/1/availability":
		if f.failState {
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"error_code": "BAD_GATEWAY", "detail": "unavailable"}`))
			return
		}
		f.integration["state"] = body["state"]
	case r.Method == http.MethodPost && path == "/admin/integrations/1/actions/refresh":
		f.refreshes++
		_, _ = w.Write([]byte(`null`))
		return
	case r.Method == http.MethodDelete && path == "/admin/integrations/1":
		_, _ = w.Write([]byte(`null`))
		return
	case r.Method == http.MethodGet && path == "/admin/integrations/1":
	default:
		w.WriteHeader(http.StatusNotFound)
		_, _ = w.Write([]byte(`{"error_code": "NOT_FOUND", "detail": "not found"}`))
		return
	}
	_ = json.NewEncoder(w).Encode(f.integration)
}

func (f *fakeIntegrationServer) set(failSave, failState bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.failSave = failSave
	f.failState = failState
}

func (f *fakeIntegrationServer) setStatus(state string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.integration["organization_status"] = map[string]any{"state": state}
}

func (f *fakeIntegrationServer) checkSaves(want int) resource.TestCheckFunc {
	return func(_ *terraform.State) error {
		f.mu.Lock()
		defer f.mu.Unlock()
		if f.saves != want {
			return fmt.Errorf("credential saves = %d, want %d", f.saves, want)
		}
		return nil
	}
}

func (f *fakeIntegrationServer) checkRefreshes(want int) resource.TestCheckFunc {
	return func(_ *terraform.State) error {
		f.mu.Lock()
		defer f.mu.Unlock()
		if f.refreshes != want {
			return fmt.Errorf("action refreshes = %d, want %d", f.refreshes, want)
		}
		return nil
	}
}

func fakeIntegrationConfig(endpoint, serverURL, availability string) string {
	return fmt.Sprintf(`
provider "onyx" {
  endpoint   = %q
  api_key    = "on_test_key"
  api_prefix = ""
}

resource "onyx_integration" "test" {
  name                                = "retry"
  server_url                          = %q
  auth_mode                           = "shared"
  auth_method                         = "api_key"
  header_template                     = { Authorization = "Bearer {api_key}" }
  organization_credentials_wo         = { api_key = "tf-key" }
  organization_credentials_wo_version = 1
  availability                        = %q
}
`, endpoint, serverURL, availability)
}

// Onyx takes a new server URL, then the key save fails. A refresh reads the new
// URL into the state, so only the pending mark makes the next apply send the key.
func TestIntegrationRetriesCredentialsThatAFailedApplyCouldNotSave(t *testing.T) {
	fake := &fakeIntegrationServer{}
	server := httptest.NewServer(fake)
	t.Cleanup(server.Close)

	resource.UnitTest(t, resource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []resource.TestStep{
			{
				Config: fakeIntegrationConfig(server.URL, "https://mcp.example.com/mcp", "available"),
				Check:  fake.checkSaves(1),
			},
			{
				PreConfig:   func() { fake.set(true, false) },
				Config:      fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "available"),
				ExpectError: regexp.MustCompile("Failed to save the Onyx integration organization credentials"),
			},
			{
				PreConfig: func() { fake.set(false, false) },
				Config:    fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "available"),
				Check:     fake.checkSaves(2),
			},
		},
	})
}

// The key save succeeds, then a later follow-up fails. Onyx rejects the key
// after that, as when an admin enters a newer key that fails, so the next apply
// must not send the configured key again.
func TestIntegrationDoesNotResendCredentialsThatAFailedApplySaved(t *testing.T) {
	fake := &fakeIntegrationServer{}
	server := httptest.NewServer(fake)
	t.Cleanup(server.Close)

	resource.UnitTest(t, resource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []resource.TestStep{
			{
				Config: fakeIntegrationConfig(server.URL, "https://mcp.example.com/mcp", "available"),
				Check:  fake.checkSaves(1),
			},
			{
				PreConfig:   func() { fake.set(false, true) },
				Config:      fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "required"),
				ExpectError: regexp.MustCompile("Failed to set the Onyx integration availability"),
			},
			{
				PreConfig: func() {
					fake.set(false, false)
					fake.setStatus("needs_reconnect")
				},
				Config: fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "required"),
				Check:  fake.checkSaves(2),
			},
		},
	})
}

// Onyx takes a new server URL, the key save fails, and then an admin
// reconnects. The next apply sends no key but still loads the new server's
// actions.
func TestIntegrationLoadsActionsAfterAnAdminReconnectsAFailedMove(t *testing.T) {
	fake := &fakeIntegrationServer{}
	server := httptest.NewServer(fake)
	t.Cleanup(server.Close)

	resource.UnitTest(t, resource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []resource.TestStep{
			{
				Config: fakeIntegrationConfig(server.URL, "https://mcp.example.com/mcp", "available"),
				Check:  resource.ComposeTestCheckFunc(fake.checkSaves(1), fake.checkRefreshes(1)),
			},
			{
				PreConfig:   func() { fake.set(true, false) },
				Config:      fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "available"),
				ExpectError: regexp.MustCompile("Failed to save the Onyx integration organization credentials"),
			},
			{
				PreConfig: func() {
					fake.set(false, false)
					fake.setStatus("connected")
				},
				Config: fakeIntegrationConfig(server.URL, "https://mcp2.example.com/mcp", "available"),
				Check:  resource.ComposeTestCheckFunc(fake.checkSaves(1), fake.checkRefreshes(2)),
			},
		},
	})
}

// A create widens access only after Onyx has the shared credentials, so
// members never get an integration that is not set up.
func TestIntegrationCreateWidensAvailabilityAfterSavingCredentials(t *testing.T) {
	fake := &fakeIntegrationServer{}
	server := httptest.NewServer(fake)
	t.Cleanup(server.Close)

	resource.UnitTest(t, resource.TestCase{
		ProtoV6ProviderFactories: testAccProtoV6ProviderFactories,
		Steps: []resource.TestStep{{
			Config: fakeIntegrationConfig(server.URL, "https://mcp.example.com/mcp", "required"),
			Check: func(*terraform.State) error {
				fake.mu.Lock()
				defer fake.mu.Unlock()
				want := []string{
					"POST /admin/integrations state=off",
					"PUT /admin/integrations/1/organization-connection",
					"POST /admin/integrations/1/actions/refresh",
					"PUT /admin/integrations/1/availability state=required",
				}
				if got := fake.calls[:min(len(fake.calls), len(want))]; !slices.Equal(got, want) {
					return fmt.Errorf("calls = %v, want %v first", fake.calls, want)
				}
				return nil
			},
		}},
	})
}
