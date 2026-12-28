package auditcmd

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/audit"
)

const backendSBOM = "/app/.cache/ms-playwright/browser.cdx.json"

// fakeGateScans swaps the gate's scans for canned results and records the
// image scans the gate was asked to run.
func fakeGateScans(t *testing.T, deps *audit.Result, depsErr error, images map[string]*audit.Result, imageErr error) *[]audit.ImageOptions {
	t.Helper()
	origDeps, origImage := runDeps, runImage
	t.Cleanup(func() { runDeps, runImage = origDeps, origImage })
	var scanned []audit.ImageOptions
	runDeps = func(opts audit.Options) (*audit.Result, error) {
		if !opts.Strict {
			t.Fatal("the gate must run the dependency audit strictly")
		}
		return deps, depsErr
	}
	runImage = func(opts audit.ImageOptions) (*audit.Result, error) {
		if !opts.Strict {
			t.Fatalf("the gate must scan %s strictly", opts.Image)
		}
		scanned = append(scanned, opts)
		if imageErr != nil {
			return nil, imageErr
		}
		return images[opts.Image], nil
	}
	return &scanned
}

func scannedImages(scanned []audit.ImageOptions) string {
	images := make([]string, len(scanned))
	for i, opts := range scanned {
		images[i] = opts.Image
	}
	return strings.Join(images, ",")
}

func scanOf(t *testing.T, scanned []audit.ImageOptions, image string) audit.ImageOptions {
	t.Helper()
	for _, opts := range scanned {
		if opts.Image == image {
			return opts
		}
	}
	t.Fatalf("%s was not scanned", image)
	return audit.ImageOptions{}
}

func writeGateScript(t *testing.T, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "base-image-ref.sh")
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body+"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestRunAuditGate_sumsBlockingAcrossScans(t *testing.T) {
	critical := audit.Finding{ID: "GHSA-1", Severity: audit.SeverityCritical}
	scanned := fakeGateScans(t, &audit.Result{Blocking: []audit.Finding{critical}}, nil, map[string]*audit.Result{
		"dhi.io/node:24@sha256:a":     {},
		"dhi.io/python:3.13@sha256:b": {Blocking: []audit.Finding{critical, critical}},
		"onyx-backend-os:audit":       {},
		"onyx-sandbox-os:audit":       {Blocking: []audit.Finding{critical}},
	}, nil)
	script := writeGateScript(t, `case "$1" in web) echo "dhi.io/node:24@sha256:a ";; model-server) echo dhi.io/python:3.13@sha256:b;; backend) echo onyx-backend-os:audit;; sandbox) echo onyx-sandbox-os:audit;; *) echo "unknown component: $1" >&2; exit 2;; esac`)

	var stdout, stderr bytes.Buffer
	err := runAuditGate(&AuditGateOptions{Script: script}, &stdout, &stderr)

	var blocking *blockingError
	if !errors.As(err, &blocking) || blocking.count != 4 {
		t.Fatalf("expected four blocking findings across the scans, got %v", err)
	}
	want := []string{"dhi.io/node:24@sha256:a", "dhi.io/python:3.13@sha256:b", "onyx-backend-os:audit", "onyx-sandbox-os:audit"}
	if scannedImages(*scanned) != strings.Join(want, ",") {
		t.Fatalf("scanned %v, want %v in order", *scanned, want)
	}
	if !strings.Contains(stderr.String(), "Scanning backend: onyx-backend-os:audit") {
		t.Fatalf("expected each scan named on stderr, got:\n%s", stderr.String())
	}
}

const legacyGateScript = `case "$1" in
  web) echo a;;
  model-server) echo b;;
  backend) echo c;;
  sandbox) echo d;;
  *) echo "unknown component: $1" >&2; exit 2;;
esac`

func TestRunAuditGate_cleanPasses(t *testing.T) {
	fakeGateScans(t, &audit.Result{}, nil, map[string]*audit.Result{"a": {}, "b": {}, "c": {}, "d": {}}, nil)
	script := writeGateScript(t, legacyGateScript)
	if err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{}); err != nil {
		t.Fatalf("expected a clean gate to pass, got %v", err)
	}
}

func TestRunAuditGate_backendBrowserCriticalFails(t *testing.T) {
	critical := audit.Finding{ID: "CVE-1", Severity: audit.SeverityCritical}
	scanned := fakeGateScans(t, &audit.Result{}, nil, map[string]*audit.Result{"a": {}, "b": {}, "c": {}, "d": {}}, nil)
	scanImage := runImage
	runImage = func(opts audit.ImageOptions) (*audit.Result, error) {
		if opts.Image == "c" && slices.Contains(opts.SBOMs, backendSBOM) {
			_, _ = scanImage(opts)
			return &audit.Result{Blocking: []audit.Finding{critical}}, nil
		}
		return scanImage(opts)
	}
	script := writeGateScript(t, legacyGateScript)

	err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{})

	var blocking *blockingError
	if !errors.As(err, &blocking) || blocking.count != 1 {
		t.Fatalf("expected the backend browser critical to fail the gate, got %v (scans %+v)", err, *scanned)
	}
}

func TestRunAuditGate_legacySandboxBrowser(t *testing.T) {
	scanned := fakeGateScans(t, &audit.Result{}, nil, map[string]*audit.Result{"a": {}, "b": {}, "c": {}, "d": {}}, nil)
	script := writeGateScript(t, legacyGateScript)
	if err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{}); err != nil {
		t.Fatalf("expected a clean gate to pass, got %v", err)
	}

	if backend := scanOf(t, *scanned, "c"); !slices.Equal(backend.SBOMs, []string{backendSBOM}) || backend.UpdatePolicyURL != "" {
		t.Fatalf("backend scan: want its browser inventory and no update policy, got %+v", backend)
	}
	if sandbox := scanOf(t, *scanned, "d"); sandbox.SandboxNPM || !slices.Equal(sandbox.SBOMs, []string{"/opt/chrome/browser.cdx.json"}) || sandbox.UpdatePolicyURL != audit.DefaultUpdatePolicyURL {
		t.Fatalf("sandbox scan: want its browser inventory with the update policy, got %+v", sandbox)
	}
	for _, image := range []string{"a", "b"} {
		if opts := scanOf(t, *scanned, image); len(opts.SBOMs) > 0 || opts.UpdatePolicyURL != "" {
			t.Fatalf("scan of %s: want the OS layer only, got %+v", image, opts)
		}
	}
}

func TestRunAuditGate_failures(t *testing.T) {
	t.Run("dependency audit error", func(t *testing.T) {
		fakeGateScans(t, nil, errors.New("osv down"), nil, nil)
		err := runAuditGate(&AuditGateOptions{Script: "unused"}, &bytes.Buffer{}, &bytes.Buffer{})
		if err == nil || !strings.Contains(err.Error(), "Audit failed: osv down") {
			t.Fatalf("expected the audit error, got %v", err)
		}
	})
	t.Run("image cannot be resolved", func(t *testing.T) {
		fakeGateScans(t, &audit.Result{}, nil, nil, nil)
		script := writeGateScript(t, `echo "no docker" >&2; exit 3`)
		err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{})
		if err == nil || !strings.Contains(err.Error(), "Failed to resolve the web image") {
			t.Fatalf("expected the resolve error, got %v", err)
		}
	})
	t.Run("component unknown to the branch is skipped", func(t *testing.T) {
		scanned := fakeGateScans(t, &audit.Result{}, nil, map[string]*audit.Result{"a": {}, "b": {}, "c": {}}, nil)
		script := writeGateScript(t, `case "$1" in web) echo a;; model-server) echo b;; backend) echo c;; *) echo "unknown component: $1" >&2; exit 2;; esac`)
		var stderr bytes.Buffer
		if err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &stderr); err != nil {
			t.Fatalf("expected the gate to pass without the sandbox, got %v", err)
		}
		if scannedImages(*scanned) != "a,b,c" || !strings.Contains(stderr.String(), "Skipping sandbox") {
			t.Fatalf("scanned %v, stderr:\n%s", *scanned, stderr.String())
		}
	})
	t.Run("image audit error", func(t *testing.T) {
		fakeGateScans(t, &audit.Result{}, nil, nil, errors.New("pull denied"))
		script := writeGateScript(t, `echo img`)
		err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{})
		if err == nil || !strings.Contains(err.Error(), "Image audit of web failed: pull denied") {
			t.Fatalf("expected the image audit error, got %v", err)
		}
	})
}

func TestRunAuditGate_sandboxRelease(t *testing.T) {
	for _, failure := range []string{"clean", "pre-inventory", "sandbox", "sandbox-container", "sandbox-rootfs", "craft-fc-host-agent", "pins", "go", "missing-rootfs", "overdue", "docker-error"} {
		t.Run(failure, func(t *testing.T) {
			script := writeGateScript(t, `
if [ "$1" = sandbox-container ] && [ "$FAIL" = docker-error ]; then
  echo "build failed" >&2
  exit 2
fi
if [ "$1" = sandbox-rootfs ] && [ "$FAIL" = missing-rootfs ]; then
  echo "unknown component: $1" >&2
  exit 2
fi
echo "$1"`)
			t.Setenv("FAIL", failure)
			t.Chdir(t.TempDir())
			if failure != "pre-inventory" {
				if err := os.MkdirAll("deployment/craft-runtime", 0o700); err != nil {
					t.Fatal(err)
				}
				if err := os.WriteFile("deployment/craft-runtime/npm-inventory.sh", nil, 0o600); err != nil {
					t.Fatal(err)
				}
			}
			goCheck := filepath.Join(filepath.Dir(script), "check-sandbox-go.sh")
			if err := os.WriteFile(goCheck, []byte(`test "$FAIL" != go`), 0o600); err != nil {
				t.Fatal(err)
			}
			images := map[string]*audit.Result{}
			for _, name := range []string{"web", "model-server", "backend", "sandbox", "sandbox-container", "craft-fc-host-agent", "sandbox-rootfs"} {
				images[name] = &audit.Result{}
				if failure == name {
					images[name].Blocking = []audit.Finding{{ID: "critical"}}
				}
			}
			if failure == "overdue" {
				images["sandbox-container"].Updates = []audit.UpdateStatus{{Blocking: true}}
			}
			result := &audit.Result{}
			if failure == "pins" {
				result.Blocking = []audit.Finding{{ID: "high"}}
			}
			pins := stubCraftFC(t, result, nil)
			scanned := fakeGateScans(t, &audit.Result{}, nil, images, nil)
			err := runAuditGate(&AuditGateOptions{Script: script, IgnoreURL: "allow"}, &bytes.Buffer{}, &bytes.Buffer{})
			if (err != nil) != (failure != "clean" && failure != "pre-inventory") {
				t.Fatalf("failure=%q err=%v", failure, err)
			}
			switch failure {
			case "missing-rootfs", "go", "overdue", "docker-error":
				return
			}
			if pins.FailOn != audit.SeverityHigh || pins.IgnoreURL != "allow" {
				t.Fatalf("wrong pin audit: %+v", pins)
			}
			for name := range images {
				got := scanOf(t, *scanned, name)
				if got.FailOn != audit.SeverityCritical || got.IgnoreURL != "allow" || got.SandboxNPM != (name == "sandbox-container" && failure != "pre-inventory") {
					t.Fatalf("wrong gate options: %+v", got)
				}
				if name == "sandbox-container" {
					if !slices.Equal(got.SBOMs, []string{"/opt/chrome/browser.cdx.json"}) || got.UpdatePolicyURL != audit.DefaultUpdatePolicyURL {
						t.Fatalf("wrong browser audit: %+v", got)
					}
				} else if name != "backend" && (len(got.SBOMs) > 0 || got.UpdatePolicyURL != "") {
					t.Fatalf("duplicate browser audit: %+v", got)
				}
			}
		})
	}
}

func TestRunAuditGate_hostGoCheck(t *testing.T) {
	for _, tc := range []struct {
		name                           string
		container, helper, wantFailure bool
	}{
		{"v6.0 host without Go helper", false, false, false},
		{"host with failing Go helper", false, true, true},
		{"current branch missing Go helper", true, false, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			script := writeGateScript(t, `
case "$1" in
  sandbox-container|sandbox-rootfs)
    if [ -z "$HAS_CONTAINER" ]; then
      echo "unknown component: $1" >&2
      exit 2
    fi;;
esac
echo img`)
			t.Setenv("HAS_CONTAINER", "")
			if tc.container {
				t.Setenv("HAS_CONTAINER", "yes")
			}
			if tc.helper {
				if err := os.WriteFile(filepath.Join(filepath.Dir(script), "check-sandbox-go.sh"), []byte("exit 1"), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			stubCraftFC(t, &audit.Result{}, nil)
			fakeGateScans(t, &audit.Result{}, nil, map[string]*audit.Result{"img": {}}, nil)
			err := runAuditGate(&AuditGateOptions{Script: script}, &bytes.Buffer{}, &bytes.Buffer{})
			if (err != nil) != tc.wantFailure || (err != nil && !strings.Contains(err.Error(), "Sandbox Go vulnerability check failed")) {
				t.Fatalf("unexpected gate result: %v", err)
			}
		})
	}
}
