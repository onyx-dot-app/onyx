package cmd

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/cli/internal/exitcodes"
	"github.com/onyx-dot-app/onyx/cli/internal/testutil"
)

func TestDeployInstallDryRun(t *testing.T) {
	t.Setenv("ONYX_DEPLOYMENT_DIR", "")
	t.Setenv("INSTALL_PREFIX", "")
	ios, out, _ := testutil.TestIOStreams()
	cmd := newDeployInstallCmd(ios)
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	// --tag skips the release lookup, so a dry run stays fully offline.
	cmd.SetArgs([]string{"--dry-run", "--tag", "v1.2.3", "--dir", filepath.Join(t.TempDir(), "onyx")})

	if err := cmd.Execute(); err != nil {
		t.Fatalf("Execute: %v", err)
	}
	got := out.String()
	for _, want := range []string{"Dry run complete", "Default image tag: v1.2.3"} {
		if !strings.Contains(got, want) {
			t.Errorf("output missing %q:\n%s", want, got)
		}
	}
}

func TestDeployInstallLegacyFlagsRedirect(t *testing.T) {
	cases := map[string]string{
		"--shutdown":    "onyx-cli deploy stop",
		"--delete-data": "onyx-cli deploy uninstall",
	}
	for flag, want := range cases {
		ios, _, _ := testutil.TestIOStreams()
		cmd := newDeployInstallCmd(ios)
		cmd.SilenceErrors = true
		cmd.SilenceUsage = true
		cmd.SetArgs([]string{flag})

		err := cmd.Execute()
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: err = %v, want mention of %q", flag, err, want)
			continue
		}
		var exitErr *exitcodes.ExitError
		if !errors.As(err, &exitErr) || exitErr.Code != exitcodes.BadRequest {
			t.Errorf("%s: exit code = %v, want BadRequest", flag, err)
		}
	}
}

func TestDeployInstallRejectsLiteWithStandard(t *testing.T) {
	ios, _, _ := testutil.TestIOStreams()
	cmd := newDeployInstallCmd(ios)
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	cmd.SetArgs([]string{"--lite", "--standard", "--dry-run"})

	err := cmd.Execute()
	if err == nil || !strings.Contains(err.Error(), "cannot be used together") {
		t.Fatalf("err = %v", err)
	}
}

func TestDeployInstallExplainsTheRemovedCraftFlag(t *testing.T) {
	ios, _, _ := testutil.TestIOStreams()
	cmd := newDeployInstallCmd(ios)
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	cmd.SetArgs([]string{"--include-craft", "--dry-run"})

	err := cmd.Execute()
	if err == nil || !strings.Contains(err.Error(), "Craft was removed") ||
		!strings.Contains(err.Error(), "--include-sandbox") {
		t.Fatalf("err = %v", err)
	}
	var exitErr *exitcodes.ExitError
	if !errors.As(err, &exitErr) || exitErr.Code != exitcodes.BadRequest {
		t.Errorf("exit code = %v, want BadRequest", err)
	}
	if f := cmd.Flags().Lookup("include-craft"); f == nil || !f.Hidden {
		t.Error("--include-craft must stay a hidden flag")
	}
}

func TestDeployInstallSandboxDryRun(t *testing.T) {
	t.Setenv("ONYX_DEPLOYMENT_DIR", "")
	t.Setenv("INSTALL_PREFIX", "")
	ios, out, _ := testutil.TestIOStreams()
	cmd := newDeployInstallCmd(ios)
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	cmd.SetArgs([]string{"--include-sandbox", "--sandbox-docker-runtime", "runsc", "--dry-run",
		"--tag", "v6.0.0", "--dir", filepath.Join(t.TempDir(), "onyx")})

	if err := cmd.Execute(); err != nil {
		t.Fatalf("Execute: %v", err)
	}
	if got := out.String(); !strings.Contains(got, "Chat sandbox containers: true") {
		t.Errorf("dry run does not show the sandbox overlay:\n%s", got)
	}
}

func TestDeployInstallRejectsLiteWithSandbox(t *testing.T) {
	ios, _, _ := testutil.TestIOStreams()
	cmd := newDeployInstallCmd(ios)
	cmd.SilenceErrors = true
	cmd.SilenceUsage = true
	cmd.SetArgs([]string{"--lite", "--include-sandbox", "--dry-run"})

	err := cmd.Execute()
	if err == nil || !strings.Contains(err.Error(), "cannot be used together") {
		t.Fatalf("err = %v", err)
	}
}

func TestInstallOnyxIsAnAlias(t *testing.T) {
	ios, _, _ := testutil.TestIOStreams()
	alias := newInstallOnyxCmd(ios)
	if alias.Use != "install-onyx" {
		t.Fatalf("Use = %q", alias.Use)
	}
	// Same flag surface as deploy install.
	for _, name := range []string{"lite", "standard", "include-sandbox", "sandbox-docker-runtime", "tag", "local", "offline", "no-prompt", "dry-run", "verbose", "no-wait", "dir", "force"} {
		if alias.Flags().Lookup(name) == nil {
			t.Errorf("alias missing --%s", name)
		}
	}
}
