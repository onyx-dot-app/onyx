package auditcmd

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"strings"

	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/audit"
)

// AuditGateOptions holds options for the `ods audit gate` command.
type AuditGateOptions struct {
	IgnoreURL string
	Script    string
}

// gateScan is one image the gate scans: the base-image-ref.sh component and
// the browser inventory it carries.
type gateScan struct {
	component string
	sbom      string
	// sbomDockerfile is the Dockerfile that writes the inventory. A release
	// branch whose Dockerfile does not write it is scanned without it.
	sbomDockerfile string
	// updatePolicy applies the sandbox browser's update deadlines.
	updatePolicy bool
}

// gateScans are the images whose OS layer ships, in scan order.
var gateScans = []gateScan{
	{component: "web"},
	{component: "model-server"},
	{component: "backend", sbom: "/app/.cache/ms-playwright/browser.cdx.json", sbomDockerfile: "backend/Dockerfile"},
	{component: "sandbox", sbom: "/opt/chrome/browser.cdx.json", updatePolicy: true},
}

// The scans behind the gate, swapped for canned results in tests.
var (
	runDeps  = audit.Run
	runImage = audit.RunImage
)

// newAuditGateCommand creates the `ods audit gate` subcommand.
func newAuditGateCommand() *cobra.Command {
	opts := &AuditGateOptions{}
	cmd := &cobra.Command{
		Use:   "gate",
		Short: "Run the deploy audit gate on the checked-out tree, as a tag build would",
		Long: `Run the deploy audit gate on the checked-out tree, as a tag build would.

Scans what deployment.yml's audit-gate scans: the lockfiles, the open Dependabot
alerts, the pinned Actions, and the OS layer each shipped image carries (the
pinned runtime base for web and model-server, the apt stages of backend and
the sandbox built from their Dockerfiles, with the browser each of them
carries). Run it from the repository root on the commit you are
about to tag; a critical here is the one that would fail the tag build. Every
scan is strict, so a source that cannot be read (gh not signed in, no
docker login dhi.io) fails the gate instead of passing silently.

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
	for _, scan := range gateScans {
		resolve := exec.Command(opts.Script, scan.component)
		resolve.Stderr = stderr
		out, err := resolve.Output()
		// The resolver exits 2 for a component it does not know: a release
		// branch from before that component joined the gate ships without it.
		var exit *exec.ExitError
		if errors.As(err, &exit) && exit.ExitCode() == 2 {
			_, _ = fmt.Fprintf(stderr, "\nSkipping %s: this branch's gate does not scan it\n", scan.component)
			continue
		}
		if err != nil {
			return failf("Failed to resolve the %s image: %v", scan.component, err)
		}
		ref := strings.TrimSpace(string(out))
		_, _ = fmt.Fprintf(stderr, "\nScanning %s: %s\n", scan.component, ref)
		imageOpts := audit.ImageOptions{
			Image:     ref,
			Format:    "text",
			FailOn:    audit.SeverityCritical,
			IgnoreURL: opts.IgnoreURL,
			Strict:    true,
			Stdout:    stdout,
			Stderr:    stderr,
		}
		if scan.sbom != "" {
			writesSBOM := true
			if scan.sbomDockerfile != "" {
				dockerfile, err := os.ReadFile(scan.sbomDockerfile)
				if err != nil {
					return failf("Failed to read %s: %v", scan.sbomDockerfile, err)
				}
				writesSBOM = bytes.Contains(dockerfile, []byte(path.Base(scan.sbom)))
			}
			if writesSBOM {
				imageOpts.SBOMs = []string{scan.sbom}
			}
		}
		if scan.updatePolicy {
			imageOpts.UpdatePolicyURL = audit.DefaultUpdatePolicyURL
		}
		res, err := runImage(imageOpts)
		if err != nil {
			return failf("Image audit of %s failed: %v", scan.component, err)
		}
		if res.BlockingUpdates() > 0 {
			return failf("%s has overdue package updates", scan.component)
		}
		blocking += len(res.Blocking)
	}
	if blocking > 0 {
		return &blockingError{count: blocking, failOn: audit.SeverityCritical}
	}
	return nil
}
