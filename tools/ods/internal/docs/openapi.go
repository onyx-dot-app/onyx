package docs

import (
	"bytes"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// internalNames are the parameters and properties that the server fills in,
// so API callers never send them.
var internalNames = []string{"tenant_id", "db_session"}

// PublicOpenAPI builds the public docs spec from an OpenAPI spec. It keeps the
// operations tagged "public", with Bearer token security, and the schemas they
// reference directly or through other schemas, in the order of the input. It
// drops the internal parameters and properties, and the schemas that only
// they reference.
func PublicOpenAPI(spec []byte) ([]byte, error) {
	decoded, err := decodeJSON(spec)
	if err != nil {
		return nil, err
	}
	input, ok := decoded.(object)
	if !ok {
		return nil, fmt.Errorf("the OpenAPI spec is not an object")
	}
	openAPIVersion, ok := input.get("openapi")
	if !ok {
		return nil, fmt.Errorf("the OpenAPI spec has no openapi version")
	}
	info, _ := input.get("info")
	version, ok := asObject(info).get("version")
	if !ok {
		return nil, fmt.Errorf("the OpenAPI spec has no info.version")
	}

	inputPaths, _ := input.get("paths")
	paths := object{}
	var refs []string
	for _, path := range asObject(inputPaths) {
		operations := object{}
		for _, method := range asObject(path.Value) {
			operation := asObject(method.Value)
			tags, _ := operation.get("tags")
			list, _ := tags.([]any)
			if !slices.Contains(list, any("public")) {
				continue
			}
			if _, ok := operation.get("security"); ok {
				operation = operation.with("security", []any{object{{"BearerAuth", []any{}}}})
			}
			operation = withoutListItems(asObject(withoutInternalProperties(operation)), "parameters", func(p any) bool {
				name, _ := asObject(p).get("name")
				return isInternal(name)
			})
			refs = appendSchemaRefs(refs, operation)
			operations = append(operations, member{method.Key, operation})
		}
		if len(operations) > 0 {
			paths = append(paths, member{path.Key, operations})
		}
	}

	components, _ := input.get("components")
	value, _ := asObject(components).get("schemas")
	inputSchemas := asObject(value)
	reached := map[string]any{}
	for len(refs) > 0 {
		name := refs[len(refs)-1]
		refs = refs[:len(refs)-1]
		if _, ok := reached[name]; ok {
			continue
		}
		schema, _ := inputSchemas.get(name)
		reached[name] = withoutInternalProperties(schema)
		refs = appendSchemaRefs(refs, reached[name])
	}
	schemas := object{}
	for _, m := range inputSchemas {
		if schema, ok := reached[m.Key]; ok {
			schemas = append(schemas, member{m.Key, schema})
		}
	}

	public := object{
		{"openapi", openAPIVersion},
		{"info", object{
			{"title", "Onyx API"},
			{"description", "Onyx API for AI-powered enterprise search and chat"},
			{"version", version},
		}},
		{"servers", []any{object{{"url", "https://cloud.onyx.app/api"}}}},
		{"paths", paths},
		{"components", object{
			{"schemas", schemas},
			{"securitySchemes", object{{"BearerAuth", object{
				{"type", "http"},
				{"scheme", "bearer"},
				{"description", "Authorization header with Bearer token"},
			}}}},
		}},
	}

	var out bytes.Buffer
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(public); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

func isInternal(name any) bool {
	s, _ := name.(string)
	return slices.Contains(internalNames, s)
}

// withoutListItems drops the items of the list at key that drop matches, and
// drops key when no item is left.
func withoutListItems(o object, key string, drop func(any) bool) object {
	value, _ := o.get(key)
	list, ok := value.([]any)
	if !ok {
		return o
	}
	kept := slices.DeleteFunc(slices.Clone(list), drop)
	if len(kept) == 0 {
		return o.without(key)
	}
	return o.with(key, kept)
}

// appendSchemaRefs appends the name of each components schema that value
// references.
func appendSchemaRefs(refs []string, value any) []string {
	switch v := value.(type) {
	case []any:
		for _, item := range v {
			refs = appendSchemaRefs(refs, item)
		}
	case object:
		for _, m := range v {
			ref, _ := m.Value.(string)
			if name, ok := strings.CutPrefix(ref, "#/components/schemas/"); ok && m.Key == "$ref" {
				refs = append(refs, name)
			}
			refs = appendSchemaRefs(refs, m.Value)
		}
	}
	return refs
}

// withoutInternalProperties drops the internal properties, and their required
// entries, from every schema in value.
func withoutInternalProperties(value any) any {
	switch v := value.(type) {
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = withoutInternalProperties(item)
		}
		return out
	case object:
		out := make(object, len(v))
		for i, m := range v {
			out[i] = member{m.Key, withoutInternalProperties(m.Value)}
		}
		value, _ := out.get("properties")
		if properties, ok := value.(object); ok {
			out = withoutListItems(out.with("properties", properties.without(internalNames...)), "required", isInternal)
		}
		return out
	}
	return value
}
