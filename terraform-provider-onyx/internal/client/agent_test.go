package client

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

const agentResponse = `{
	"id": 4,
	"name": "support",
	"description": "answers support questions",
	"is_public": true,
	"is_listed": true,
	"installation_policy": "AVAILABLE",
	"builtin_persona": true,
	"icon_name": null,
	"display_priority": null,
	"starter_messages": [{"name": "Refunds", "message": "How do refunds work?"}],
	"tools": [{"id": 7}, {"id": 9}],
	"document_sets": [{"id": 2}],
	"labels": [{"id": 5}],
	"users": [{"id": "3f2b7c1e-0000-4000-8000-000000000001"}],
	"groups": [11],
	"hierarchy_nodes": [{"id": 21}],
	"attached_documents": [{"id": "doc-1"}],
	"default_model_configuration_id": null,
	"system_prompt": "be helpful",
	"task_prompt": "",
	"datetime_aware": false,
	"replace_base_system_prompt": false
}`

func TestCreateAgentSendsFullBody(t *testing.T) {
	c, captured := newTestServer(t, http.StatusOK, agentResponse)
	agent, err := c.CreateAgent(context.Background(), AgentWrite{
		Name:           "support",
		Description:    "answers support questions",
		DocumentSetIDs: []int64{2},
		ToolIDs:        []int64{7, 9},
		SystemPrompt:   "be helpful",
	})
	if err != nil {
		t.Fatal(err)
	}
	if agent.ID != 4 || agent.Name != "support" {
		t.Errorf("unexpected agent: %+v", agent)
	}
	if captured.Method != http.MethodPost || captured.Path != "/persona" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}
	body := bodyAsMap(t, captured.Body)
	// Every field the provider owns is sent on every write, so the server's
	// "null means leave unchanged" never applies.
	for _, field := range []string{
		"name", "description", "document_set_ids", "tool_ids", "system_prompt",
		"task_prompt", "datetime_aware", "is_public", "installation_policy", "starter_messages",
		"label_ids", "users", "groups",
	} {
		if _, ok := body[field]; !ok {
			t.Errorf("%s must be present: the write is a full replace", field)
		}
	}
	// Create sends empty lists, so a revived deleted agent drops its old
	// attachments.
	for _, field := range []string{"hierarchy_node_ids", "document_ids"} {
		list, ok := body[field].([]any)
		if !ok || len(list) != 0 {
			t.Errorf("%s = %v, want an empty list on create", field, body[field])
		}
	}
}

func TestUpdateAgentUsesPatchWithIDInPath(t *testing.T) {
	c, captured := newTestServer(t, http.StatusOK, agentResponse)
	if _, err := c.UpdateAgent(context.Background(), 4, AgentWrite{Name: "support"}); err != nil {
		t.Fatal(err)
	}
	if captured.Method != http.MethodPatch || captured.Path != "/persona/4" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}
	// Omitted lists keep the attachments made in the admin panel.
	body := bodyAsMap(t, captured.Body)
	for _, field := range []string{"hierarchy_node_ids", "document_ids"} {
		if _, ok := body[field]; ok {
			t.Errorf("%s must be omitted on update so Onyx keeps the stored value", field)
		}
	}
}

func TestGetAgentAndDelete(t *testing.T) {
	c, captured := newTestServer(t, http.StatusOK, agentResponse)
	if _, err := c.GetAgent(context.Background(), 4); err != nil {
		t.Fatal(err)
	}
	if captured.Method != http.MethodGet || captured.Path != "/persona/4" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}

	c, captured = newTestServer(t, http.StatusOK, `null`)
	if err := c.DeleteAgent(context.Background(), 4); err != nil {
		t.Fatal(err)
	}
	if captured.Method != http.MethodDelete || captured.Path != "/persona/4" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}
}

// is_listed is not on the upsert body; it has an admin-only endpoint.
func TestSetAgentListed(t *testing.T) {
	c, captured := newTestServer(t, http.StatusOK, `null`)
	if err := c.SetAgentListed(context.Background(), 4, false); err != nil {
		t.Fatal(err)
	}
	if captured.Method != http.MethodPatch || captured.Path != "/admin/persona/4/listed" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}
	if bodyAsMap(t, captured.Body)["is_listed"] != false {
		t.Errorf("unexpected body: %s", captured.Body)
	}
}

// The snapshot nests each relation as an object, so the ids the provider
// stores have to be pulled out of them.
func TestAgentIDAccessors(t *testing.T) {
	c, _ := newTestServer(t, http.StatusOK, agentResponse)
	agent, err := c.GetAgent(context.Background(), 4)
	if err != nil {
		t.Fatal(err)
	}
	if got := agent.ToolIDs(); len(got) != 2 || got[0] != 7 || got[1] != 9 {
		t.Errorf("ToolIDs() = %v, want [7 9]", got)
	}
	if got := agent.DocumentSetIDs(); len(got) != 1 || got[0] != 2 {
		t.Errorf("DocumentSetIDs() = %v, want [2]", got)
	}
	if got := agent.LabelIDs(); len(got) != 1 || got[0] != 5 {
		t.Errorf("LabelIDs() = %v, want [5]", got)
	}
	if got := agent.UserIDs(); len(got) != 1 || got[0] != "3f2b7c1e-0000-4000-8000-000000000001" {
		t.Errorf("UserIDs() = %v", got)
	}
}

// A deleted agent answers 400, not 404, so "gone" cannot be read off the
// status alone. LookupAgent confirms against the listing instead.
func TestLookupAgentTreatsAMissingAgentAsGone(t *testing.T) {
	for _, tc := range []struct {
		name      string
		listBody  string
		wantFound bool
		wantErr   bool
	}{
		{"absent from the listing", `[{"id": 9}]`, false, false},
		{"still listed", `[{"id": 4}]`, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				if r.URL.Path == "/admin/persona" {
					_, _ = w.Write([]byte(tc.listBody))
					return
				}
				w.WriteHeader(http.StatusBadRequest)
				_, _ = w.Write([]byte(`{"message": "Agent with ID 4 does not exist"}`))
			}))
			defer server.Close()

			_, found, err := newFastRetryClient(server.URL).LookupAgent(context.Background(), 4)
			if found != tc.wantFound {
				t.Errorf("found = %v, want %v", found, tc.wantFound)
			}
			if (err != nil) != tc.wantErr {
				t.Errorf("err = %v, wantErr %v", err, tc.wantErr)
			}
		})
	}
}

// The upsert ignores display_priority once the agent exists, so it has to go
// through the endpoint that takes a map of agent id to priority.
func TestSetAgentDisplayPriority(t *testing.T) {
	c, captured := newTestServer(t, http.StatusOK, `null`)
	if err := c.SetAgentDisplayPriority(context.Background(), 4, 2); err != nil {
		t.Fatal(err)
	}
	if captured.Method != http.MethodPatch || captured.Path != "/admin/agents/display-priorities" {
		t.Errorf("%s %s", captured.Method, captured.Path)
	}
	priorities, ok := bodyAsMap(t, captured.Body)["display_priority_map"].(map[string]any)
	if !ok {
		t.Fatalf("unexpected body: %s", captured.Body)
	}
	if priorities["4"] != float64(2) {
		t.Errorf("display_priority_map = %v, want {\"4\": 2}", priorities)
	}
}
