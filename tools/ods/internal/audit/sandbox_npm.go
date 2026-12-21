package audit

import (
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"strings"

	"github.com/google/osv-scanner/v2/pkg/models"
	"github.com/google/osv-scanner/v2/pkg/osvscanner"
)

const sandboxNPMInventory = "/opt/onyx/npm.cdx.json"

func scanSandboxNPM(image string, stderr io.Writer) (*sbomResult, error) {
	dir, err := os.MkdirTemp("", "ods-npm-*")
	if err != nil {
		return nil, err
	}
	defer func() { _ = os.RemoveAll(dir) }()
	path := filepath.Join(dir, filepath.Base(sandboxNPMInventory))
	components, err := extractSBOM(image, sandboxNPMInventory, path, stderr)
	if err != nil {
		return nil, err
	}
	for _, c := range components {
		purl := "pkg:npm/" + strings.Replace(c.Name, "@", "%40", 1) + "@" + url.QueryEscape(c.Version)
		if c.Type != "library" || c.Name == "" || c.Version == "" || c.PURL != purl || c.BOMRef != purl {
			return nil, fmt.Errorf("invalid installed npm component %q at %q", c.Name, c.Version)
		}
	}
	res, err := osvscanner.DoScan(osvscanner.ScannerActions{
		LockfilePaths: []string{path}, ShowAllPackages: true,
	})
	if err != nil && !errors.Is(err, osvscanner.ErrVulnerabilitiesFound) {
		return nil, err
	}
	return npmReport(components, res, image)
}

// A successful SBOM parse can still omit a package. Require a result for
// every installed version, including those with no advisory.
func npmReport(components []sbomComponent, res models.VulnerabilityResults, image string) (*sbomResult, error) {
	scanned := map[string]bool{}
	for _, src := range res.Results {
		for _, p := range src.Packages {
			if p.Package.Ecosystem == "npm" {
				scanned[p.Package.Name+"@"+p.Package.Version] = true
			}
		}
	}
	result := &sbomResult{Findings: imageFindingsFromResults(res, image+":"+sandboxNPMInventory)}
	for _, c := range components {
		if !scanned[c.Name+"@"+c.Version] {
			return nil, fmt.Errorf("OSV missed npm package %s@%s", c.Name, c.Version)
		}
		result.ScannedPackages = append(result.ScannedPackages, ScannedPackage{Ecosystem: "npm", Package: c.Name})
	}
	return result, nil
}
