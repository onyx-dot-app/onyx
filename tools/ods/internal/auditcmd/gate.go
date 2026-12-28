package auditcmd

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/audit"
)

// AuditGateOptions holds options for the `ods audit gate` command.
type AuditGateOptions struct {
	IgnoreURL string
	Script    string
}

// Resolve the container first. Release branches through v6.0 carry Chrome
// on the sandbox OS target and do not have a separate container target.
var gateImages = []string{"web", "model-server", "backend", "sandbox-container", "sandbox", "craft-fc-host-agent", "sandbox-rootfs"}

var (
	runDeps  = audit.Run
	runImage = audit.RunImage
)

func newAuditGateCommand() *cobra.Command {
	opts := &AuditGateOptions{}
	cmd := &cobra.Command{
		Use:   "gate",
		Short: "Run the deploy audit gate on the checked-out tree, as a tag build would",
		Long: `Run the deploy audit gate on the checked-out tree, as a tag build would.

Check dependencies, Dependabot alerts, Actions, application bases and the
sandbox images built from this checkout. Scan the sandbox browser inventory
once and enforce its update policy. Check installed npm packages when the
branch builds the npm inventory. Check the kernel and Firecracker pins when
the branch builds a host agent. Run its Go vulnerability check on branches
that ship the check. Critical image findings, high or critical pin
findings, reachable Go vulnerabilities and failed scans stop the gate.

Run from the repository root with Docker, Go, gh and registry access.

Example usage:

    $ git switch release/v4.7
    $ ods audit gate && git tag v4.7.11 && git push origin v4.7.11`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			exitOnError(runAuditGate(opts, cmd.OutOrStdout(), cmd.ErrOrStderr()))
		},
	}
	cmd.Flags().StringVar(&opts.IgnoreURL, "ignore-url", audit.DefaultIgnoreURL, "S3 URL of the advisory allowlist")
	cmd.Flags().StringVar(&opts.Script, "base-image-script", ".github/scripts/base-image-ref.sh", "Script printing the image to scan for a component")
	return cmd
}

func runAuditGate(opts *AuditGateOptions, stdout, stderr io.Writer) error {
	result, err := runDeps(audit.Options{
		Format:    "text",
		FailOn:    audit.SeverityCritical,
		IgnoreURL: opts.IgnoreURL,
		Strict:    true,
		Stdout:    stdout,
		Stderr:    stderr,
	})
	if err != nil {
		return failf("Audit failed: %v", err)
	}
	blocking := len(result.Blocking)
	var hasContainer, hasHost bool
	for _, component := range gateImages {
		resolve := exec.Command(opts.Script, component)
		var diagnostic bytes.Buffer
		resolve.Stderr = io.MultiWriter(stderr, &diagnostic)
		out, err := resolve.Output()
		var exit *exec.ExitError
		// An image build can also exit 2. Only the resolver's explicit
		// unknown-component response identifies an older branch.
		if !hasContainer && errors.As(err, &exit) && exit.ExitCode() == 2 &&
			strings.TrimSpace(diagnostic.String()) == "unknown component: "+component {
			_, _ = fmt.Fprintf(stderr, "\nSkipping %s: this branch's gate does not scan it\n", component)
			continue
		}
		if err != nil {
			return failf("Failed to resolve the %s image: %v", component, err)
		}
		ref := strings.TrimSpace(string(out))
		if ref == "" {
			return failf("No image returned for %s", component)
		}
		_, _ = fmt.Fprintf(stderr, "\nScanning %s: %s\n", component, ref)
		imageOpts := audit.ImageOptions{
			Image:     ref,
			Format:    "text",
			FailOn:    audit.SeverityCritical,
			IgnoreURL: opts.IgnoreURL,
			Strict:    true,
			Stdout:    stdout,
			Stderr:    stderr,
		}
		switch component {
		case "backend":
			imageOpts.SBOMs = []string{"/app/.cache/ms-playwright/browser.cdx.json"}
		case "craft-fc-host-agent":
			hasHost = true
		case "sandbox-container":
			hasContainer = true
			// Older checkouts build containers without an npm inventory.
			_, err := os.Stat("deployment/craft-runtime/npm-inventory.sh")
			imageOpts.SandboxNPM = !errors.Is(err, os.ErrNotExist)
		}
		if component == "sandbox-container" || (component == "sandbox" && !hasContainer) {
			imageOpts.SBOMs = []string{"/opt/chrome/browser.cdx.json"}
			imageOpts.UpdatePolicyURL = audit.DefaultUpdatePolicyURL
		}
		res, err := runImage(imageOpts)
		if err != nil {
			return failf("Image audit of %s failed: %v", component, err)
		}
		if res.BlockingUpdates() > 0 {
			return failf("%s has overdue package updates", component)
		}
		blocking += len(res.Blocking)
	}
	if hasHost {
		// Release v6.0 has the host agent but predates both the Go check
		// and the separate container. Newer releases require the helper.
		helper := filepath.Join(filepath.Dir(opts.Script), "check-sandbox-go.sh")
		if _, err := os.Stat(helper); !hasContainer && errors.Is(err, os.ErrNotExist) {
			_, _ = fmt.Fprintln(stderr, "Skipping sandbox Go check: this branch predates the helper")
		} else {
			check := exec.Command("bash", helper)
			check.Stdout, check.Stderr = stdout, stderr
			if err := check.Run(); err != nil {
				return failf("Sandbox Go vulnerability check failed: %v", err)
			}
		}
		if err := runAuditCraftFC(&AuditCraftFCOptions{FailOn: "high", Format: "text", IgnoreURL: opts.IgnoreURL}, stdout, stderr); err != nil {
			return err
		}
	}
	if blocking > 0 {
		return &blockingError{count: blocking, failOn: audit.SeverityCritical}
	}
	return nil
}
