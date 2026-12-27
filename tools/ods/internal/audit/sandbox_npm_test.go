package audit

import (
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/google/osv-scanner/v2/pkg/models"
)

type npmTransport struct{}

func (npmTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	return &http.Response{StatusCode: http.StatusOK, Header: http.Header{"Content-Type": {"application/json"}}, Body: io.NopCloser(strings.NewReader(`{"results":[{},{}]}`))}, nil
}

func TestSandboxNPMInventory(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "npm.cdx.json")
	docker := `#!/bin/sh
case "$1" in
 create) echo fixture;;
 cp) test "$2" = fixture:/opt/onyx/npm.cdx.json && cp "$INVENTORY" "$3";;
 rm) ;;
 *) exit 1;;
esac`
	if err := os.WriteFile(filepath.Join(dir, "docker"), []byte(docker), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("INVENTORY", path)
	original := http.DefaultTransport
	http.DefaultTransport = npmTransport{}
	t.Cleanup(func() { http.DefaultTransport = original })
	opts := ImageOptions{Image: "test", SandboxNPM: true, SBOMOnly: true, Stdout: io.Discard, Stderr: io.Discard, FailOn: SeverityCritical}
	if _, err := RunImage(opts); err == nil {
		t.Fatal("missing inventory passed")
	}
	const inventory = `{"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"components":[
 {"type":"library","name":"npm","version":"11.17.0","purl":"pkg:npm/npm@11.17.0","bom-ref":"pkg:npm/npm@11.17.0"},
 {"type":"library","name":"@npmcli/foo","version":"1.2.3+build","purl":"pkg:npm/%40npmcli/foo@1.2.3%2Bbuild","bom-ref":"pkg:npm/%40npmcli/foo@1.2.3%2Bbuild"}]}`
	for _, invalid := range []string{`{"components":[]}`, strings.Replace(inventory, "pkg:npm/", "pkg:pypi/", 1), strings.Replace(inventory, "11.17.0", "11.16.0", 1)} {
		if err := os.WriteFile(path, []byte(invalid), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := RunImage(opts); err == nil {
			t.Fatal("invalid inventory passed")
		}
	}
	if err := os.WriteFile(path, []byte(inventory), 0600); err != nil {
		t.Fatal(err)
	}
	result, err := RunImage(opts)
	if err != nil {
		t.Fatal(err)
	}
	if len(result.ScannedPackages) != 2 || result.ScannedPackages[1] != (ScannedPackage{Ecosystem: "npm", Package: "@npmcli/foo"}) {
		t.Fatalf("packages: %+v", result.ScannedPackages)
	}
}

func TestSandboxNPMCoverage(t *testing.T) {
	components := []sbomComponent{{Name: "playwright-core", Version: "1.0.0"}, {Name: "playwright-core", Version: "2.0.0"}}
	packages := []models.PackageVulns{
		{Package: models.PackageInfo{Name: "playwright-core", Version: "1.0.0", Ecosystem: "npm"}, Groups: []models.GroupInfo{{IDs: []string{"GHSA-test"}, MaxSeverity: "9.8"}}},
		{Package: models.PackageInfo{Name: "playwright-core", Version: "2.0.0", Ecosystem: "npm"}},
	}
	results := models.VulnerabilityResults{Results: []models.PackageSource{{Packages: packages}}}
	got, err := npmReport(components, results, "img")
	if err != nil {
		t.Fatal(err)
	}
	if len(got.Findings) != 1 || got.Findings[0].Severity != SeverityCritical || got.Findings[0].Source != SourceImage || got.Findings[0].Manifest != "img:"+sandboxNPMInventory {
		t.Fatalf("bad findings: %+v", got.Findings)
	}
	// The image scanner can also find the browser service's lockfile.
	imageFindings := imageFindingsFromResults(results, "img")
	merged := filterFindings(append(imageFindings, got.Findings...), "", SeverityCritical)
	if len(merged.Blocking) != 1 {
		t.Fatalf("duplicate image and npm results: %+v", merged.Blocking)
	}
	packages[1].Package.Version = "1.0.0"
	if _, err := npmReport(components, results, "img"); err == nil || !strings.Contains(err.Error(), "playwright-core@2.0.0") {
		t.Fatalf("partial scan: %v", err)
	}
}
