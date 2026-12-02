package install

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/cli/internal/deploy/dockercmd"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/state"
)

// proxyRunningHandler reports a running sandbox-proxy container in the
// project, as the removed Craft overlay (or the sandbox overlay) leaves it.
func proxyRunningHandler(c dockercmd.Command) (dockercmd.Result, error) {
	if a := argv(c); strings.Contains(a, " ps ") && strings.Contains(a, "{{.Names}}") {
		return dockercmd.Result{Stdout: "onyx-sandbox-proxy-1\tabc\n"}, nil
	}
	return healthyDockerHandler(c)
}

// proxyStoppedHandler reports the sandbox-proxy container only to `ps -a`:
// the container exists but is stopped.
func proxyStoppedHandler(c dockercmd.Command) (dockercmd.Result, error) {
	if a := argv(c); strings.Contains(a, " ps -a ") {
		return dockercmd.Result{Stdout: "onyx-sandbox-proxy-1\tabc\n"}, nil
	}
	return healthyDockerHandler(c)
}

func writeCraftOverlay(t *testing.T, root, content string) string {
	t.Helper()
	overlay := filepath.Join(root, filepath.FromSlash(craftOverlayRel))
	if err := os.WriteFile(overlay, []byte(content), 0600); err != nil {
		t.Fatal(err)
	}
	return overlay
}

func sandboxFixture(t *testing.T) string {
	t.Helper()
	isolateEnv(t)
	shimDockerOnPath(t)
	root := t.TempDir()
	deps := testDeps(t, &fakeRunner{handler: healthyDockerHandler}, notFoundServer(t))
	if err := RunInstall(context.Background(), deps, Options{
		NoPrompt: true, IncludeSandbox: true, Tag: "v6.0.0", Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("fixture install: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	return root
}

// Craft was removed, so an upgrade retires its overlay. The user's copy is
// kept as a backup, ENABLE_CRAFT leaves .env, and `up` removes the
// sandbox-proxy container that only the overlay defined.
func TestUpgradeRetiresEditedCraftOverlayWithBackup(t *testing.T) {
	runner := &fakeRunner{handler: healthyDockerHandler}
	root := installFixture(t, runner, "v4.0.0")
	overlay := writeCraftOverlay(t, root, "# my craft edits\n")
	envPath := filepath.Join(root, "deployment", ".env")
	env, err := os.ReadFile(envPath)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(envPath, append(env, []byte("ENABLE_CRAFT=true\n")...), 0600); err != nil {
		t.Fatal(err)
	}

	upgrade := &fakeRunner{handler: healthyDockerHandler}
	deps := testDeps(t, upgrade, notFoundServer(t))
	if err := RunUpgrade(context.Background(), deps, Options{
		NoPrompt: true, Tag: "v4.2.0", Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunUpgrade: %v\noutput:\n%s", err, outBuf(deps).String())
	}

	if _, err := os.Stat(overlay); !os.IsNotExist(err) {
		t.Errorf("craft overlay still on disk: %v", err)
	}
	backups, err := filepath.Glob(overlay + ".bak-*")
	if err != nil || len(backups) != 1 {
		t.Fatalf("want one backup of the craft overlay, got %v (%v)", backups, err)
	}
	if got, _ := os.ReadFile(backups[0]); string(got) != "# my craft edits\n" {
		t.Errorf("backup content = %q", got)
	}
	if info, err := os.Stat(backups[0]); err != nil || info.Mode().Perm() != 0600 {
		t.Errorf("backup must keep the overlay's 0600 mode: %v, %v", info, err)
	}
	if out := outBuf(deps).String(); !strings.Contains(out, filepath.Base(backups[0])) {
		t.Errorf("output does not name the backup:\n%s", out)
	}
	if up := lastUp(t, upgrade); !strings.Contains(up, "--remove-orphans") ||
		strings.Contains(up, "docker-compose.craft.yml") {
		t.Errorf("up must drop the overlay and remove its orphaned services: %q", up)
	}
	if env, _ := os.ReadFile(envPath); Var(string(env), "ENABLE_CRAFT") != "" {
		t.Errorf("ENABLE_CRAFT still in .env:\n%s", env)
	}
}

// An overlay the CLI wrote and the user never touched needs no backup.
func TestUpgradeRetiresUneditedCraftOverlayWithoutBackup(t *testing.T) {
	runner := &fakeRunner{handler: healthyDockerHandler}
	root := installFixture(t, runner, "v4.0.0")
	const content = "# craft overlay as the CLI wrote it\n"
	overlay := writeCraftOverlay(t, root, content)
	m, err := state.Load(root)
	if err != nil || m == nil {
		t.Fatalf("manifest: %v, %v", m, err)
	}
	if err := m.RecordFile(root, craftOverlayRel, []byte(content)); err != nil {
		t.Fatal(err)
	}
	if err := m.Save(root); err != nil {
		t.Fatal(err)
	}

	deps := testDeps(t, &fakeRunner{handler: healthyDockerHandler}, notFoundServer(t))
	if err := RunUpgrade(context.Background(), deps, Options{
		NoPrompt: true, Tag: "v4.2.0", Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunUpgrade: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if _, err := os.Stat(overlay); !os.IsNotExist(err) {
		t.Errorf("craft overlay still on disk: %v", err)
	}
	if backups, _ := filepath.Glob(overlay + ".bak-*"); len(backups) != 0 {
		t.Errorf("unedited overlay was backed up: %v", backups)
	}
	m, err = state.Load(root)
	if err != nil || m == nil {
		t.Fatalf("manifest after upgrade: %v, %v", m, err)
	}
	if _, ok := m.Files[craftOverlayRel]; ok {
		t.Error("manifest still records the craft overlay")
	}
}

// With the sandbox overlay on, its own sandbox-proxy service replaces the
// Craft one, so retiring the Craft overlay must not add --remove-orphans.
func TestCraftRetirementWithSandboxKeepsOrphans(t *testing.T) {
	for name, run := range map[string]func(Deps, Options) error{
		"install": func(d Deps, o Options) error { return RunInstall(context.Background(), d, o) },
		"upgrade": func(d Deps, o Options) error { return RunUpgrade(context.Background(), d, o) },
	} {
		t.Run(name, func(t *testing.T) {
			root := sandboxFixture(t)
			overlay := writeCraftOverlay(t, root, "# old craft overlay\n")

			runner := &fakeRunner{handler: proxyRunningHandler}
			deps := testDeps(t, runner, notFoundServer(t))
			if err := run(deps, Options{
				NoPrompt: true, Tag: "v6.0.1", Dir: root, NoWait: true, Force: true,
			}); err != nil {
				t.Fatalf("%s: %v\noutput:\n%s", name, err, outBuf(deps).String())
			}
			if _, err := os.Stat(overlay); !os.IsNotExist(err) {
				t.Errorf("craft overlay still on disk: %v", err)
			}
			up := lastUp(t, runner)
			if strings.Contains(up, "--remove-orphans") {
				t.Errorf("up removes orphans while the sandbox overlay is on: %q", up)
			}
			if !strings.Contains(up, "-f docker-compose.sandbox.yml") {
				t.Errorf("up dropped the sandbox overlay: %q", up)
			}
		})
	}
}

// A run that removed the overlay can fail before `up`. The proxy container it
// left must still go on a later run, which no longer sees the overlay.
func TestRerunRemovesLeftoverCraftProxy(t *testing.T) {
	runner := &fakeRunner{handler: healthyDockerHandler}
	root := installFixture(t, runner, "v4.0.0")

	withProxy := &fakeRunner{handler: proxyRunningHandler}
	deps := testDeps(t, withProxy, notFoundServer(t))
	if err := RunInstall(context.Background(), deps, Options{
		NoPrompt: true, Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunInstall: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if up := lastUp(t, withProxy); !strings.Contains(up, "--remove-orphans") {
		t.Errorf("up must remove the leftover sandbox-proxy: %q", up)
	}

	plain := &fakeRunner{handler: healthyDockerHandler}
	deps = testDeps(t, plain, notFoundServer(t))
	if err := RunInstall(context.Background(), deps, Options{
		NoPrompt: true, Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunInstall: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if up := lastUp(t, plain); strings.Contains(up, "--remove-orphans") {
		t.Errorf("up removes orphans with nothing to retire: %q", up)
	}
}

// --standard switches a lite deployment to standard and says so.
func TestStandardFlagLeavesLite(t *testing.T) {
	root := installFixture(t, &fakeRunner{handler: healthyDockerHandler}, "v4.0.0")
	runner := &fakeRunner{handler: healthyDockerHandler}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunInstall(context.Background(), deps, Options{
		NoPrompt: true, Standard: true, Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunInstall: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if up := lastUp(t, runner); strings.Contains(up, "docker-compose.onyx-lite.yml") {
		t.Errorf("up still stacks the lite overlay: %q", up)
	}
	if m, _ := state.Load(root); m == nil || m.Mode != state.ModeStandard {
		t.Errorf("manifest = %+v, want standard mode", m)
	}
}

// A stopped proxy container is still an orphan that only --remove-orphans
// removes.
func TestRerunRemovesStoppedCraftProxy(t *testing.T) {
	root := installFixture(t, &fakeRunner{handler: healthyDockerHandler}, "v4.0.0")
	runner := &fakeRunner{handler: proxyStoppedHandler}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunInstall(context.Background(), deps, Options{
		NoPrompt: true, Dir: root, NoWait: true,
	}); err != nil {
		t.Fatalf("RunInstall: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if up := lastUp(t, runner); !strings.Contains(up, "--remove-orphans") {
		t.Errorf("up must remove the stopped sandbox-proxy: %q", up)
	}
}

// `deploy stop` loads the overlays on disk, so Compose no longer stops the
// proxy of a removed Craft overlay. Stop stops it by its container ID.
func TestStopStopsLeftoverCraftProxy(t *testing.T) {
	root := installFixture(t, &fakeRunner{handler: healthyDockerHandler}, "v4.0.0")
	runner := &fakeRunner{handler: proxyRunningHandler}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunStop(context.Background(), deps, Options{Dir: root}); err != nil {
		t.Fatalf("RunStop: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	stopped := false
	for _, c := range runner.calls {
		if strings.HasSuffix(argv(c), " stop abc") {
			stopped = true
		}
	}
	if !stopped {
		t.Errorf("stop did not stop the leftover sandbox-proxy; calls: %v", runner.calls)
	}
}

// With the sandbox overlay on, Compose stops its own sandbox-proxy.
func TestStopLeavesSandboxProxyToCompose(t *testing.T) {
	root := sandboxFixture(t)
	runner := &fakeRunner{handler: proxyRunningHandler}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunStop(context.Background(), deps, Options{Dir: root}); err != nil {
		t.Fatalf("RunStop: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	for _, c := range runner.calls {
		if strings.HasSuffix(argv(c), " stop abc") {
			t.Errorf("stop stopped the sandbox overlay's own proxy by ID: %s", argv(c))
		}
	}
}

// A leftover proxy that does not stop fails `deploy stop`.
func TestStopFailsWhenLeftoverCraftProxyDoesNotStop(t *testing.T) {
	root := installFixture(t, &fakeRunner{handler: healthyDockerHandler}, "v4.0.0")
	runner := &fakeRunner{handler: func(c dockercmd.Command) (dockercmd.Result, error) {
		if strings.HasSuffix(argv(c), " stop abc") {
			return dockercmd.Result{}, errors.New("boom")
		}
		return proxyRunningHandler(c)
	}}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunStop(context.Background(), deps, Options{Dir: root}); err == nil {
		t.Fatalf("RunStop succeeded although the proxy did not stop\noutput:\n%s", outBuf(deps).String())
	}
}

// A failed `docker ps` warns and does not fail `deploy stop`.
func TestStopWarnsWhenTheProxyProbeFails(t *testing.T) {
	root := installFixture(t, &fakeRunner{handler: healthyDockerHandler}, "v4.0.0")
	runner := &fakeRunner{handler: func(c dockercmd.Command) (dockercmd.Result, error) {
		if a := argv(c); strings.Contains(a, " ps ") && strings.Contains(a, "{{.Names}}") {
			return dockercmd.Result{}, errors.New("daemon gone")
		}
		return healthyDockerHandler(c)
	}}
	deps := testDeps(t, runner, notFoundServer(t))
	if err := RunStop(context.Background(), deps, Options{Dir: root}); err != nil {
		t.Fatalf("RunStop: %v\noutput:\n%s", err, outBuf(deps).String())
	}
	if out := outBuf(deps).String(); !strings.Contains(out, "Could not check for a sandbox-proxy") {
		t.Errorf("no warning for the failed probe; output:\n%s", out)
	}
}
