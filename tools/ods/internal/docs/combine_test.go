package docs

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

const minimalDocsJSON = `{"navigation": {"pages": ["index"]}}`

func writeTree(t *testing.T, root string, files map[string]string) {
	t.Helper()
	for name, content := range files {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
}

func readFile(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

// combineVersions writes one docs tree per version and combines them.
func combineVersions(t *testing.T, versions map[string]map[string]string) (string, []string) {
	t.Helper()
	in := t.TempDir()
	for version, files := range versions {
		writeTree(t, filepath.Join(in, version), files)
	}
	out := filepath.Join(t.TempDir(), "site")
	combined, err := Combine(in, out)
	if err != nil {
		t.Fatalf("Combine: %v", err)
	}
	return out, combined
}

func TestCombine_ordersVersionsNewestFirst(t *testing.T) {
	in := t.TempDir()
	for _, v := range []string{"v5.2", "v5.10", "v4.11", "v5.1"} {
		writeTree(t, filepath.Join(in, v), map[string]string{"docs.json": minimalDocsJSON, "index.mdx": v})
	}
	writeTree(t, in, map[string]string{"v5.3": "a file, not a version", "notes/docs.json": minimalDocsJSON})

	out := filepath.Join(t.TempDir(), "site")
	versions, err := Combine(in, out)
	if err != nil {
		t.Fatalf("Combine: %v", err)
	}

	if want := []string{"v5.10", "v5.2", "v5.1", "v4.11"}; !reflect.DeepEqual(versions, want) {
		t.Fatalf("expected %v, got %v", want, versions)
	}
	if got := readFile(t, filepath.Join(out, "index.mdx")); got != "v5.10" {
		t.Fatalf("expected v5.10 at the root, got %q", got)
	}
	for _, v := range versions[1:] {
		if got := readFile(t, filepath.Join(out, v, "index.mdx")); got != v {
			t.Fatalf("expected %s under %s/, got %q", v, v, got)
		}
	}
	for _, name := range []string{"v5.10", "notes", "v5.3"} {
		if _, err := os.Stat(filepath.Join(out, name)); !os.IsNotExist(err) {
			t.Fatalf("expected no %s in the site, got err=%v", name, err)
		}
	}
}

func TestCombine_removesSiteFilesFromOlderVersionsOnly(t *testing.T) {
	tree := map[string]string{"docs.json": minimalDocsJSON, "style.css": "body {}", "custom.css": "a {}"}
	out, _ := combineVersions(t, map[string]map[string]string{"v5.2": tree, "v5.1": tree})

	for _, name := range []string{"docs.json", "style.css", "custom.css", "v5.1/custom.css"} {
		if _, err := os.Stat(filepath.Join(out, name)); err != nil {
			t.Fatalf("expected %s: %v", name, err)
		}
	}
	for _, name := range []string{"v5.1/docs.json", "v5.1/style.css"} {
		if _, err := os.Stat(filepath.Join(out, name)); !os.IsNotExist(err) {
			t.Fatalf("expected no %s, got err=%v", name, err)
		}
	}
}

func TestCombine_mergesDocsJSON(t *testing.T) {
	t.Run("keeps the latest site settings and lists every version and spec", func(t *testing.T) {
		latest := `{"$schema": "s", "name": "Onyx — docs",
			"navigation": {"global": {"anchors": [{"anchor": "Site", "href": "https://onyx.app"}]},
				"tabs": [{"tab": "Guides", "pages": ["welcome"]}]},
			"api": {"playground": {"display": "interactive"}, "openapi": "old.json"},
			"footer": {}}`
		older := `{"name": "Old", "navigation": {"global": {"anchors": []}, "tabs": [{"tab": "Old", "pages": ["welcome"]}]}}`
		out, _ := combineVersions(t, map[string]map[string]string{
			"v5.2": {"docs.json": latest},
			"v5.1": {"docs.json": older},
			"v5.0": {"docs.json": older},
		})

		want := `{
  "$schema": "s",
  "name": "Onyx \u2014 docs",
  "navigation": {
    "versions": [
      {
        "version": "v5.2",
        "tabs": [
          {
            "tab": "Guides",
            "pages": [
              "welcome"
            ]
          }
        ],
        "tag": "Latest"
      },
      {
        "version": "v5.1",
        "tabs": [
          {
            "tab": "Old",
            "pages": [
              "v5.1/welcome"
            ]
          }
        ]
      },
      {
        "version": "v5.0",
        "tabs": [
          {
            "tab": "Old",
            "pages": [
              "v5.0/welcome"
            ]
          }
        ]
      }
    ],
    "global": {
      "anchors": [
        {
          "anchor": "Site",
          "href": "https://onyx.app"
        }
      ]
    }
  },
  "api": {
    "playground": {
      "display": "interactive"
    },
    "openapi": [
      "developers/api_reference/openapi.json",
      "v5.1/developers/api_reference/openapi.json",
      "v5.0/developers/api_reference/openapi.json"
    ]
  },
  "footer": {}
}
`
		if got := readFile(t, filepath.Join(out, "docs.json")); got != want {
			t.Fatalf("expected\n%s\ngot\n%s", want, got)
		}
	})

	t.Run("adds an api section when the latest version has none", func(t *testing.T) {
		out, _ := combineVersions(t, map[string]map[string]string{
			"v5.2": {"docs.json": `{"navigation": {"pages": ["index"]}, "name": "Onyx"}`},
		})
		want := `{
  "navigation": {
    "versions": [
      {
        "version": "v5.2",
        "pages": [
          "index"
        ],
        "tag": "Latest"
      }
    ]
  },
  "name": "Onyx",
  "api": {
    "openapi": [
      "developers/api_reference/openapi.json"
    ]
  }
}
`
		if got := readFile(t, filepath.Join(out, "docs.json")); got != want {
			t.Fatalf("expected\n%s\ngot\n%s", want, got)
		}
	})
}

func TestCombine_prefixesNestedNavigationOfOlderVersions(t *testing.T) {
	older := `{"navigation": {"pages": ["top"], "tabs": [{"tab": "Guides", "href": "/guides", "groups": [{"group": "Start", "pages": [
		"welcome",
		{"group": "Nested", "pages": ["nested/page", {"group": "Deeper", "pages": ["nested/deeper"]}]},
		"https://example.com/external"
	]}]}]}}`
	out, _ := combineVersions(t, map[string]map[string]string{
		"v5.2": {"docs.json": minimalDocsJSON},
		"v5.1": {"docs.json": older},
	})

	site, err := decodeJSON([]byte(readFile(t, filepath.Join(out, "docs.json"))))
	if err != nil {
		t.Fatal(err)
	}
	navigation, _ := site.(object).get("navigation")
	versions, _ := navigation.(object).get("versions")
	var got strings.Builder
	encodeJSON(&got, versions.([]any)[1], "")

	want := `{
  "version": "v5.1",
  "pages": [
    "v5.1/top"
  ],
  "tabs": [
    {
      "tab": "Guides",
      "href": "/guides",
      "groups": [
        {
          "group": "Start",
          "pages": [
            "v5.1/welcome",
            {
              "group": "Nested",
              "pages": [
                "v5.1/nested/page",
                {
                  "group": "Deeper",
                  "pages": [
                    "v5.1/nested/deeper"
                  ]
                }
              ]
            },
            "https://example.com/external"
          ]
        }
      ]
    }
  ]
}`
	if got.String() != want {
		t.Fatalf("expected\n%s\ngot\n%s", want, got.String())
	}
}

func TestCombine_rewritesRootRelativeLinksInOlderVersions(t *testing.T) {
	cases := []struct{ name, in, want string }{
		{"page link", "[Page](/page)", "[Page](/v5.1/page)"},
		{"fragment kept", "[Part](/page#part)", "[Part](/v5.1/page#part)"},
		{"query kept", "[Tab](/page?tab=a)", "[Tab](/v5.1/page?tab=a)"},
		{"trailing slash", `<a href="/guides/setup/">`, `<a href="/v5.1/guides/setup/">`},
		{"folder page", "[Guides](/guides)", "[Guides](/v5.1/guides)"},
		{"index page", "[Guides](/guides/index)", "[Guides](/v5.1/guides/index)"},
		{"markdown page", "[Notes](/notes)", "[Notes](/v5.1/notes)"},
		{"asset", `<img src="/assets/logo.png" />`, `<img src="/v5.1/assets/logo.png" />`},
		{"snippet import", "import Note from '/snippets/note.mdx';", "import Note from '/v5.1/snippets/note.mdx';"},
		{"missing page keeps the root destination", "[Gone](/removed-page)", "[Gone](/removed-page)"},
		{"removed site file", `"/docs.json"`, `"/docs.json"`},
		{"other host", "[CDN](//page)", "[CDN](//page)"},
		{"external URL", "[Ext](https://example.com/page)", "[Ext](https://example.com/page)"},
		{"bare path in prose", "Open /page here", "Open /page here"},
	}
	var in, want []string
	for _, c := range cases {
		in = append(in, c.in)
		want = append(want, c.want)
	}
	links := strings.Join(in, "\n") + "\n"
	tree := map[string]string{
		"docs.json":         minimalDocsJSON,
		"links.mdx":         links,
		"page.mdx":          "",
		"notes.md":          "",
		"guides/index.mdx":  "",
		"guides/setup.mdx":  "",
		"assets/logo.png":   "",
		"snippets/note.mdx": "",
		"custom.css":        `a { background: url("/assets/logo.png"); }`,
		"widget.jsx":        `export const W = () => <a href="/page">W</a>;`,
		"data.json":         `{"link": "(/page)"}`,
	}
	out, _ := combineVersions(t, map[string]map[string]string{"v5.2": tree, "v5.1": tree})

	got := strings.Split(strings.TrimSuffix(readFile(t, filepath.Join(out, "v5.1", "links.mdx")), "\n"), "\n")
	for i, c := range cases {
		if got[i] != want[i] {
			t.Errorf("%s: expected %q, got %q", c.name, want[i], got[i])
		}
	}
	if got := readFile(t, filepath.Join(out, "links.mdx")); got != links {
		t.Errorf("expected the latest version's links unchanged, got\n%s", got)
	}
	for name, wantContent := range map[string]string{
		"v5.1/custom.css": `a { background: url("/v5.1/assets/logo.png"); }`,
		"v5.1/widget.jsx": `export const W = () => <a href="/v5.1/page">W</a>;`,
		"v5.1/data.json":  `{"link": "(/page)"}`,
	} {
		if got := readFile(t, filepath.Join(out, name)); got != wantContent {
			t.Errorf("%s: expected %q, got %q", name, wantContent, got)
		}
	}
}

func TestCombine_qualifiesOpenAPIFrontmatterWithTheVersionSpec(t *testing.T) {
	page := strings.Join([]string{
		"---",
		`openapi: "POST /chat/send"`,
		"openapi: GET /unquoted",
		"openapi: 'DELETE /single'",
		"openapi: PUT",
		"openapi: PATCH /after-a-bare-method",
		`openapi: "get /lowercase"`,
		"openapi: /other.json GET /explicit",
		`  openapi: "GET /indented"`,
		"---",
		"",
	}, "\n")
	qualified := func(spec string) string {
		return strings.Join([]string{
			"---",
			`openapi: "` + spec + ` POST /chat/send"`,
			"openapi: " + spec + " GET /unquoted",
			"openapi: '" + spec + " DELETE /single'",
			"openapi: " + spec + " PUT",
			"openapi: " + spec + " PATCH /after-a-bare-method",
			`openapi: "get /lowercase"`,
			"openapi: /other.json GET /explicit",
			`  openapi: "GET /indented"`,
			"---",
			"",
		}, "\n")
	}
	tree := map[string]string{"docs.json": minimalDocsJSON, "api/send.mdx": page}
	out, _ := combineVersions(t, map[string]map[string]string{"v5.2": tree, "v5.1": tree})

	for name, want := range map[string]string{
		"api/send.mdx":      qualified("/developers/api_reference/openapi.json"),
		"v5.1/api/send.mdx": qualified("/v5.1/developers/api_reference/openapi.json"),
	} {
		if got := readFile(t, filepath.Join(out, name)); got != want {
			t.Errorf("%s: expected\n%s\ngot\n%s", name, want, got)
		}
	}
}

func TestCombine_writesUniversalNewlinesOnlyToRewrittenFiles(t *testing.T) {
	tree := map[string]string{
		"docs.json":   minimalDocsJSON,
		"page.mdx":    "",
		"same.mdx":    "a\r\nb\r\n",
		"changed.mdx": "[P](/page)\r\nend\r",
	}
	out, _ := combineVersions(t, map[string]map[string]string{"v5.2": tree, "v5.1": tree})

	for name, want := range map[string]string{
		"same.mdx":         "a\r\nb\r\n",
		"v5.1/same.mdx":    "a\r\nb\r\n",
		"changed.mdx":      "[P](/page)\r\nend\r",
		"v5.1/changed.mdx": "[P](/v5.1/page)\nend\n",
	} {
		if got := readFile(t, filepath.Join(out, name)); got != want {
			t.Errorf("%s: expected %q, got %q", name, want, got)
		}
	}
}

func TestCombine_errors(t *testing.T) {
	cases := []struct {
		name    string
		files   map[string]string
		makeOut bool
		want    string
	}{
		{"no version folders", map[string]string{"docs/docs.json": minimalDocsJSON}, false, "no vX.Y folders in"},
		{"out dir exists", map[string]string{"v5.2/docs.json": minimalDocsJSON}, true, "already exists"},
		{"missing docs.json", map[string]string{"v5.2/index.mdx": ""}, false, "docs.json"},
		{"invalid docs.json", map[string]string{"v5.2/docs.json": "{"}, false, "v5.2/docs.json"},
		{"docs.json without navigation", map[string]string{"v5.2/docs.json": `{"name": "x"}`}, false, "no navigation object"},
		{"docs.json that is not an object", map[string]string{"v5.2/docs.json": `[]`}, false, "is not an object"},
		{"api that is not an object", map[string]string{"v5.2/docs.json": `{"navigation": {}, "api": []}`}, false, "api that is not an object"},
		{"page that is not UTF-8", map[string]string{"v5.2/docs.json": minimalDocsJSON, "v5.2/bad.mdx": "\xff"}, false, "is not UTF-8"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			in := t.TempDir()
			writeTree(t, in, c.files)
			out := filepath.Join(t.TempDir(), "site")
			if c.makeOut {
				if err := os.Mkdir(out, 0o755); err != nil {
					t.Fatal(err)
				}
			}
			_, err := Combine(in, out)
			if err == nil || !strings.Contains(err.Error(), c.want) {
				t.Fatalf("expected an error containing %q, got %v", c.want, err)
			}
		})
	}

	if _, err := Combine(filepath.Join(t.TempDir(), "missing"), filepath.Join(t.TempDir(), "site")); err == nil {
		t.Fatal("expected an error for a missing versions dir")
	}
}
