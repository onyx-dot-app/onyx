package cmd

import (
	"bytes"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// devtoolDocsRepo creates a repository with fake bun, mint and venv python
// tools and returns the root and the call log of each tool. The fake python
// writes a tagged spec with one public operation.
func devtoolDocsRepo(t *testing.T, bunBody, mintBody string) (root, bunCalls, mintCalls, pythonCalls string) {
	t.Helper()
	bin := devtoolBinDir(t)
	root = devtoolRepo(t)
	for _, dir := range []string{"web", "backend", "documentation/developers/api_reference", ".venv/bin"} {
		if err := os.MkdirAll(filepath.Join(root, dir), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	bunCalls = devtoolFakeTool(t, bin, "bun", bunBody)
	mintCalls = devtoolFakeTool(t, bin, "mint", mintBody)
	pythonCalls = devtoolFakeTool(t, filepath.Join(root, ".venv", "bin"), "python",
		"while read -r _; do :; done\n"+`printf '%s' '{"openapi": "3.1.0", "info": {"version": "1"}, "paths": {"/chat": {"post": {"tags": ["public"]}}, "/admin": {"get": {}}}}' > "$6"`+"\n")
	return root, bunCalls, mintCalls, pythonCalls
}

func TestDocsGenerate_buildsTokensThenSVGsThenTheOpenAPISpec(t *testing.T) {
	root, bunCalls, _, pythonCalls := devtoolDocsRepo(t, "", "")
	web, docsDir, backend := filepath.Join(root, "web"), filepath.Join(root, "documentation"), filepath.Join(root, "backend")

	if err := runDocsGenerate(root, false); err != nil {
		t.Fatalf("runDocsGenerate: %v", err)
	}

	wantBun := []devtoolCall{
		{web, []string{"run", "--cwd", "lib/shared", "build:tokens"}},
		{web, []string{"lib/opal/scripts/bundle-css.mjs"}},
		{web, []string{"lib/opal/scripts/export-svgs.tsx", docsDir + "/scripts/generated_assets.json", docsDir}},
	}
	if got := devtoolCalls(t, bunCalls); !reflect.DeepEqual(got, wantBun) {
		t.Fatalf("expected bun calls %v, got %v", wantBun, got)
	}

	python := devtoolCalls(t, pythonCalls)
	if len(python) != 1 {
		t.Fatalf("expected one python call, got %v", python)
	}
	tmp := filepath.Dir(python[0].Args[3])
	wantPython := []devtoolCall{
		{backend, []string{"-", "schema", "-o", filepath.Join(tmp, "openapi.json"), "--tagged-for-docs", filepath.Join(tmp, "tagged.json")}},
	}
	if !reflect.DeepEqual(python, wantPython) {
		t.Fatalf("expected python calls %v, got %v", wantPython, python)
	}
	spec, err := os.ReadFile(filepath.Join(docsDir, "developers", "api_reference", "openapi.json"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(spec), `"/chat"`) || strings.Contains(string(spec), `"/admin"`) {
		t.Fatalf("expected the public spec of the tagged spec, got %s", spec)
	}
	if _, err := os.Stat(tmp); !os.IsNotExist(err) {
		t.Fatalf("expected the schema temp dir to be removed, got err=%v", err)
	}
}

func TestDocsGenerate_checkOnlyChecksTheSVGs(t *testing.T) {
	root, bunCalls, _, pythonCalls := devtoolDocsRepo(t, "", "")
	writeFile(t, filepath.Join(root, "web", "lib", "opal", "dist", "root.css"), "")
	docsDir := filepath.Join(root, "documentation")

	cmd := NewDocsCommand()
	cmd.SetArgs([]string{"generate", "--check"})
	if err := cmd.Execute(); err != nil {
		t.Fatalf("Execute: %v", err)
	}

	want := []devtoolCall{
		{filepath.Join(root, "web"), []string{"lib/opal/scripts/export-svgs.tsx", docsDir + "/scripts/generated_assets.json", docsDir, "--check"}},
	}
	if got := devtoolCalls(t, bunCalls); !reflect.DeepEqual(got, want) {
		t.Fatalf("expected bun calls %v, got %v", want, got)
	}
	if got := devtoolCalls(t, pythonCalls); got != nil {
		t.Fatalf("expected no python calls, got %v", got)
	}
}

func TestDocsCheck_generatesThenRunsMint(t *testing.T) {
	root, _, mintCalls, pythonCalls := devtoolDocsRepo(t, "", "")
	docsDir := filepath.Join(root, "documentation")

	cmd := NewDocsCommand()
	cmd.SetArgs([]string{"check"})
	if err := cmd.Execute(); err != nil {
		t.Fatalf("Execute: %v", err)
	}

	if got := devtoolCalls(t, pythonCalls); len(got) != 1 {
		t.Fatalf("expected the full generate to run, got python calls %v", got)
	}
	want := []devtoolCall{{docsDir, []string{"validate"}}, {docsDir, []string{"broken-links"}}}
	if got := devtoolCalls(t, mintCalls); !reflect.DeepEqual(got, want) {
		t.Fatalf("expected mint calls %v, got %v", want, got)
	}
}

func TestDocsConnectorGrid_writesTheSnippetOfTheRepository(t *testing.T) {
	root := devtoolRepo(t)
	docsDir := filepath.Join(root, "documentation")
	writeFile(t, filepath.Join(docsDir, "docs.json"), `{"navigation": {"group": "Supported Connectors", "pages": ["admins/connectors/official/slack"]}}`)
	writeFile(t, filepath.Join(docsDir, "scripts", "generated_assets.json"), `{"assets": [{"out": "assets/overview/core_features/connectors/slack.svg"}]}`)
	writeFile(t, filepath.Join(docsDir, "admins", "connectors", "official", "slack.mdx"), "---\ntitle: Slack\n---\n")
	writeFile(t, filepath.Join(docsDir, "snippets", "other.mdx"), "")

	var out bytes.Buffer
	if current, err := runDocsConnectorGrid(false, &out); err != nil || !current {
		t.Fatalf("expected a written snippet, got current=%v err=%v", current, err)
	}
	if got, want := out.String(), "wrote snippets/connector-grid.mdx (1 connectors)\n"; got != want {
		t.Fatalf("expected %q, got %q", want, got)
	}
}

func TestDocsCombine_writesTheSite(t *testing.T) {
	in := t.TempDir()
	writeFile(t, filepath.Join(in, "v5.1", "docs.json"), `{"navigation": {"pages": ["index"]}}`)
	writeFile(t, filepath.Join(in, "v5.2", "docs.json"), `{"navigation": {"pages": ["index"]}}`)
	out := filepath.Join(t.TempDir(), "site")

	cmd := NewDocsCommand()
	cmd.SetArgs([]string{"combine", in, out})
	if err := cmd.Execute(); err != nil {
		t.Fatalf("Execute: %v", err)
	}

	if _, err := os.Stat(filepath.Join(out, "v5.1")); err != nil {
		t.Fatalf("expected the older version under v5.1/: %v", err)
	}
}
