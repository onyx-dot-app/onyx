package docs

import (
	"strings"
	"testing"
)

func encodeForTest(t *testing.T, in string) string {
	t.Helper()
	value, err := decodeJSON([]byte(in))
	if err != nil {
		t.Fatalf("decodeJSON(%q): %v", in, err)
	}
	var b strings.Builder
	encodeJSON(&b, value, "")
	return b.String()
}

// The expected values are the output of Python's json.dumps(json.loads(in)).
func TestEncodeJSON_writesNumbersLikePython(t *testing.T) {
	cases := map[string]string{
		"1.5":                 "1.5",
		"100.0":               "100.0",
		"2.5E+3":              "2500.0",
		"1e15":                "1000000000000000.0",
		"1e16":                "1e+16",
		"12345678901234567.0": "1.2345678901234568e+16",
		"0.0001":              "0.0001",
		"0.00001":             "1e-05",
		"1.25e-7":             "1.25e-07",
		"-0.0":                "-0.0",
		"-0":                  "0",
		"3":                   "3",
		"-12":                 "-12",
	}
	for in, want := range cases {
		if got := encodeForTest(t, in); got != want {
			t.Errorf("%s: expected %s, got %s", in, want, got)
		}
	}
}

// The expected value is the output of Python's json.dumps(json.loads(in), indent=2).
func TestEncodeJSON_writesStructureAndStringsLikePython(t *testing.T) {
	in := `{"a": [], "b": {}, "c": "q\"\\\n\r\b\f\t\u0001\u007f é — 😀 </>", "d": [true, false, null], "a": 2}`
	want := `{
  "a": 2,
  "b": {},
  "c": "q\"\\\n\r\b\f\t\u0001\u007f \u00e9 \u2014 \ud83d\ude00 </>",
  "d": [
    true,
    false,
    null
  ]
}`
	if got := encodeForTest(t, in); got != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got)
	}
}

func TestDecodeJSON_rejectsInvalidInput(t *testing.T) {
	for _, in := range []string{`{"a": }`, `[1, 2`, `{"a": 1} {}`, ``} {
		if _, err := decodeJSON([]byte(in)); err == nil {
			t.Errorf("expected an error for %q", in)
		}
	}
}
