package docs

import (
	"bytes"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

const schemaRefPrefix = "#/components/schemas/"

// internalNames are the parameters and properties that the server fills in,
// so API callers never send them.
var internalNames = []string{"tenant_id", "db_session"}

// PublicOpenAPI builds the public docs spec from an OpenAPI spec. It keeps the
// operations tagged "public", with Bearer token security, and the schemas they
// reference directly or through other schemas, in the order of the input. It
// drops the internal parameters of those operations and the internal
// properties of those schemas.
func PublicOpenAPI(spec []byte) ([]byte, error) {
	decoded, err := decodeJSON(spec)
	if err != nil {
		return nil, err
	}
	input, ok := decoded.(object)
	if !ok {
		return nil, fmt.Errorf("the OpenAPI spec is not an object")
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
			refs = appendSchemaRefs(refs, operation)
			if _, ok := operation.get("security"); ok {
				operation = operation.with("security", []any{object{{"BearerAuth", []any{}}}})
			}
			value, _ := operation.get("parameters")
			if parameters, ok := value.([]any); ok {
				parameters = slices.DeleteFunc(slices.Clone(parameters), func(p any) bool {
					name, _ := asObject(p).get("name")
					s, _ := name.(string)
					return slices.Contains(internalNames, s)
				})
				if len(parameters) > 0 {
					operation = operation.with("parameters", parameters)
				} else {
					operation = operation.without("parameters")
				}
			}
			operations = append(operations, member{method.Key, operation})
		}
		if len(operations) > 0 {
			paths = append(paths, member{path.Key, operations})
		}
	}

	components, _ := input.get("components")
	value, _ := asObject(components).get("schemas")
	inputSchemas := asObject(value)
	referenced := map[string]bool{}
	for len(refs) > 0 {
		name := refs[len(refs)-1]
		refs = refs[:len(refs)-1]
		if referenced[name] {
			continue
		}
		referenced[name] = true
		schema, _ := inputSchemas.get(name)
		refs = appendSchemaRefs(refs, schema)
	}
	schemas := object{}
	for _, schema := range inputSchemas {
		if referenced[schema.Key] {
			schemas = append(schemas, member{schema.Key, withoutInternalProperties(schema.Value)})
		}
	}

	openAPIVersion, ok := input.get("openapi")
	if !ok {
		openAPIVersion = "3.1.0"
	}
	info, _ := input.get("info")
	version, ok := asObject(info).get("version")
	if !ok {
		version = "1.0.0"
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

func asObject(value any) object {
	o, _ := value.(object)
	return o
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
			if ref, ok := m.Value.(string); ok && m.Key == "$ref" && strings.HasPrefix(ref, schemaRefPrefix) {
				refs = append(refs, ref[strings.LastIndex(ref, "/")+1:])
			}
			refs = appendSchemaRefs(refs, m.Value)
		}
	}
	return refs
}

// withoutInternalProperties drops the internal properties of a schema and of
// the schemas it composes or holds as items or additional properties. Property
// schemas keep their own properties.
func withoutInternalProperties(value any) any {
	schema, ok := value.(object)
	if !ok {
		return value
	}
	if properties, ok := schema.get("properties"); ok {
		if properties, ok := properties.(object); ok {
			schema = schema.with("properties", properties.without(internalNames...))
			if value, ok := schema.get("required"); ok {
				if required, ok := value.([]any); ok {
					kept := slices.DeleteFunc(slices.Clone(required), func(name any) bool {
						s, _ := name.(string)
						return slices.Contains(internalNames, s)
					})
					if len(kept) > 0 {
						schema = schema.with("required", kept)
					} else {
						schema = schema.without("required")
					}
				}
			}
		}
	}
	for _, key := range []string{"allOf", "oneOf", "anyOf"} {
		value, _ := schema.get(key)
		if list, ok := value.([]any); ok {
			cleaned := make([]any, len(list))
			for i, item := range list {
				cleaned[i] = withoutInternalProperties(item)
			}
			schema = schema.with(key, cleaned)
		}
	}
	for _, key := range []string{"items", "additionalProperties"} {
		if value, ok := schema.get(key); ok {
			schema = schema.with(key, withoutInternalProperties(value))
		}
	}
	return schema
}
