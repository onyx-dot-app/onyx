package docs

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

// publicOpenAPIPart builds the public spec of spec and returns the compact
// JSON of the member at path.
func publicOpenAPIPart(t *testing.T, spec string, path ...string) string {
	t.Helper()
	out, err := PublicOpenAPI([]byte(spec))
	if err != nil {
		t.Fatalf("PublicOpenAPI: %v", err)
	}
	value, err := decodeJSON(out)
	if err != nil {
		t.Fatalf("decodeJSON: %v", err)
	}
	for _, key := range path {
		value, _ = asObject(value).get(key)
	}
	var data bytes.Buffer
	enc := json.NewEncoder(&data)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(value); err != nil {
		t.Fatal(err)
	}
	return strings.TrimSuffix(data.String(), "\n")
}

func TestPublicOpenAPI_keepsPublicOperationsWithBearerSecurity(t *testing.T) {
	spec := `{
		"openapi": "3.1.0",
		"info": {"title": "Onyx", "version": "5.2.0"},
		"paths": {
			"/z/chat": {
				"post": {"tags": ["chat", "public"], "summary": "Send", "security": [{"APIKeyHeader": []}]},
				"get": {"tags": ["chat"]},
				"parameters": [{"name": "path-level"}]
			},
			"/admin": {"get": {"tags": ["admin"]}},
			"/a/search": {"get": {"summary": "Search <docs>", "tags": ["public"]}}
		}
	}`

	got := publicOpenAPIPart(t, spec)
	want := `{"openapi":"3.1.0",` +
		`"info":{"title":"Onyx API","description":"Onyx API for AI-powered enterprise search and chat","version":"5.2.0"},` +
		`"servers":[{"url":"https://cloud.onyx.app/api"}],` +
		`"paths":{` +
		`"/z/chat":{"post":{"tags":["chat","public"],"summary":"Send","security":[{"BearerAuth":[]}]}},` +
		`"/a/search":{"get":{"summary":"Search <docs>","tags":["public"]}}},` +
		`"components":{"schemas":{},"securitySchemes":{"BearerAuth":{"type":"http","scheme":"bearer","description":"Authorization header with Bearer token"}}}}`
	if got != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got)
	}
}

func TestPublicOpenAPI_defaultsTheVersions(t *testing.T) {
	if got, want := publicOpenAPIPart(t, `{}`, "openapi"), `"3.1.0"`; got != want {
		t.Fatalf("expected openapi %s, got %s", want, got)
	}
	if got, want := publicOpenAPIPart(t, `{}`, "info", "version"), `"1.0.0"`; got != want {
		t.Fatalf("expected info version %s, got %s", want, got)
	}
}

func TestPublicOpenAPI_keepsReferencedSchemasInInputOrder(t *testing.T) {
	spec := `{
		"paths": {
			"/chat": {"post": {"tags": ["public"],
				"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Request"}}}},
				"responses": {"200": {"$ref": "#/components/responses/Ok"}}
			}},
			"/admin": {"get": {"tags": ["admin"], "responses": {"200": {"schema": {"$ref": "#/components/schemas/Admin"}}}}}
		},
		"components": {"schemas": {
			"Zeta": {"type": "string"},
			"Admin": {"type": "object"},
			"Unused": {"$ref": "#/components/schemas/Admin"},
			"Message": {"type": "object", "properties": {"kind": {"anyOf": [{"$ref": "#/components/schemas/Zeta"}]}}},
			"Request": {"type": "object", "properties": {"messages": {"type": "array", "items": {"$ref": "#/components/schemas/Message"}}}}
		}}
	}`

	got := publicOpenAPIPart(t, spec, "components", "schemas")
	want := `{"Zeta":{"type":"string"},` +
		`"Message":{"type":"object","properties":{"kind":{"anyOf":[{"$ref":"#/components/schemas/Zeta"}]}}},` +
		`"Request":{"type":"object","properties":{"messages":{"type":"array","items":{"$ref":"#/components/schemas/Message"}}}}}`
	if got != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got)
	}
}

func TestPublicOpenAPI_removesInternalParameters(t *testing.T) {
	spec := `{"paths": {
		"/chat": {"post": {
			"parameters": [{"name": "tenant_id", "in": "query"}, {"name": "limit", "in": "query"}, {"name": "db_session"}],
			"tags": ["public"]
		}},
		"/search": {"get": {"parameters": [{"name": "db_session"}], "tags": ["public"]}}
	}}`

	got := publicOpenAPIPart(t, spec, "paths")
	want := `{"/chat":{"post":{"parameters":[{"name":"limit","in":"query"}],"tags":["public"]}},` +
		`"/search":{"get":{"tags":["public"]}}}`
	if got != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got)
	}
}

func TestPublicOpenAPI_removesInternalPropertiesFromSchemas(t *testing.T) {
	spec := `{
		"paths": {"/chat": {"post": {"tags": ["public"], "x": {"$ref": "#/components/schemas/Request"}}}},
		"components": {"schemas": {"Request": {
			"properties": {"tenant_id": {"type": "string"}, "query": {"type": "string"}},
			"required": ["tenant_id", "query"],
			"title": "Request",
			"allOf": [{"properties": {"db_session": {}}, "required": ["db_session"], "type": "object"}],
			"items": {"properties": {"tenant_id": {}, "kept": {}}},
			"additionalProperties": {"oneOf": [{"properties": {"db_session": {}}}]},
			"anyOf": [{"properties": {"nested": {"properties": {"tenant_id": {}}}}}]
		}}}
	}`

	got := publicOpenAPIPart(t, spec, "components", "schemas", "Request")
	want := `{"properties":{"query":{"type":"string"}},` +
		`"required":["query"],` +
		`"title":"Request",` +
		`"allOf":[{"properties":{},"type":"object"}],` +
		`"items":{"properties":{"kept":{}}},` +
		`"additionalProperties":{"oneOf":[{"properties":{}}]},` +
		`"anyOf":[{"properties":{"nested":{"properties":{"tenant_id":{}}}}}]}`
	if got != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got)
	}
}

func TestPublicOpenAPI_errors(t *testing.T) {
	for _, spec := range []string{`{"paths": `, `[]`} {
		if _, err := PublicOpenAPI([]byte(spec)); err == nil {
			t.Fatalf("expected an error for %s", spec)
		}
	}
}
