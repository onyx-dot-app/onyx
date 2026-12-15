package docs

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestObject_keepsKeyOrderThroughDecodeAndMarshal(t *testing.T) {
	in := `{"z":1,"a":{"y":[true,null,"<b>"],"b":{}},"m":"Onyx — docs"}`
	value, err := decodeJSON([]byte(in))
	if err != nil {
		t.Fatalf("decodeJSON: %v", err)
	}
	var out strings.Builder
	enc := json.NewEncoder(&out)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(value); err != nil {
		t.Fatalf("Encode: %v", err)
	}
	if out.String() != in+"\n" {
		t.Fatalf("expected %s, got %s", in, out.String())
	}
	if _, err := decodeJSON([]byte(`{"a": 1} {}`)); err == nil {
		t.Fatal("expected an error for data after the top-level value")
	}
}
