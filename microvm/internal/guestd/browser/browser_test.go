package browser

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browsertest"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
)

func TestMain(m *testing.M) {
	browsertest.Main()
	os.Exit(m.Run())
}

// newFake returns a Browser of fake services, their env and a profile dir.
func newFake(t *testing.T, mode string) (*Browser, []string, string) {
	t.Helper()
	b := New(Config{
		Binary:        "/opt/chrome/chrome",
		ServiceScript: browsertest.ServiceScript,
		Node:          browsertest.Binary(t),
		SocketDir:     filepath.Join(shortDir(t), "run"),
		SessionsRoot:  "/sessions",
		Isolator:      execs.ProcessGroups{},
		Env:           []string{"HOME=/home/onyx-browser"},
		StartTimeout:  10 * time.Second,
	})
	t.Cleanup(func() { _, _ = b.Stop() })
	return b, []string{browsertest.EnvMode + "=" + mode, "HOME=/home/sandbox", "HTTPS_PROXY=http://127.0.0.1:3128"},
		filepath.Join(t.TempDir(), "chrome")
}

func runningPID(b *Browser) int {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run == nil || b.run.exited() {
		return 0
	}
	return b.run.pid
}

func TestStop(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	if stopped, err := b.Stop(); err != nil || stopped {
		t.Fatalf("stop with no browser: %v %v", stopped, err)
	}
	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	if stopped, err := b.Stop(); err != nil || !stopped {
		t.Fatalf("stop: %v %v", stopped, err)
	}
	if alive(pid) {
		t.Fatal("the service outlived Stop")
	}
	if _, err := os.Stat(filepath.Join(profile, browsertest.FlushedFile)); err != nil {
		t.Fatalf("Stop did not let the service close Chrome cleanly: %v", err)
	}
	if stopped, err := b.Stop(); err != nil || stopped {
		t.Fatalf("second stop: %v %v", stopped, err)
	}
}

func TestStartFailureHasStderr(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeFail)
	_, err := b.Start(context.Background(), profile, env, nil)
	if err == nil || !strings.Contains(err.Error(), "boom") {
		t.Fatalf("start of a failing service: %v", err)
	}
	if stopped, _ := b.Stop(); stopped {
		t.Fatal("a failed start left a browser")
	}
}

// prepare runs once before each launch, never while a service runs, and its
// failure launches nothing.
func TestPrepareRunsBeforeEachLaunch(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	ctx := context.Background()
	calls := 0
	prepare := func() error {
		calls++
		if b.run != nil { // Start holds b.mu

			return errors.New("prepare ran while the service runs")
		}
		return nil
	}
	for range 2 {
		if _, err := b.Start(ctx, profile, env, &Prep{Run: prepare}); err != nil {
			t.Fatal(err)
		}
	}
	if calls != 1 {
		t.Fatalf("prepare ran %d times for one launch", calls)
	}
	other := filepath.Join(t.TempDir(), "chrome")
	if _, err := b.Start(ctx, other, env, &Prep{Run: func() error { return errors.New("no owner") }}); err == nil || !strings.Contains(err.Error(), "no owner") {
		t.Fatalf("start with a failed prepare: %v", err)
	}
	if _, err := os.Stat(filepath.Join(other, browsertest.LaunchedFile)); err == nil {
		t.Fatal("the service started after a failed prepare")
	}
}

// A profile that fails its check keeps the browser of another profile
// running: the check runs before the stop.
func TestAProfileThatFailsItsCheckKeepsTheRunningBrowser(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	ctx := context.Background()
	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	other := filepath.Join(t.TempDir(), "chrome")
	ran := false
	prep := &Prep{Check: func() error { return errors.New("not a directory") }, Run: func() error { ran = true; return nil }}
	if _, err := b.Start(ctx, other, env, prep); err == nil || !strings.Contains(err.Error(), "not a directory") {
		t.Fatalf("start with a failed check: %v", err)
	}
	if ran || runningPID(b) != pid {
		t.Fatal("a profile that failed its check stopped the running browser")
	}
}

// A call that goes away during the preparation launches nothing.
func TestAStartCanceledDuringThePreparationLaunchesNothing(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	prep := &Prep{Run: func() error { cancel(); return nil }}
	if _, err := b.Start(ctx, profile, env, prep); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled during the preparation: %v", err)
	}
	if b.launches != 0 || b.run != nil {
		t.Fatal("the service started after the call went away")
	}
}

func TestCanceledStartKeepsTheBrowser(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := b.Start(ctx, profile, env, nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled start: %v", err)
	}
	if runningPID(b) != pid {
		t.Fatal("a canceled start stopped the running browser")
	}
}

type stuckIsolator struct{ made map[string]bool }

func (s *stuckIsolator) NewGroup(id string) (execs.Group, error) {
	if s.made[id] {
		return nil, fmt.Errorf("group %s exists", id)
	}
	s.made[id] = true
	g, _ := execs.ProcessGroups{}.NewGroup(id)
	return stuckGroup{g}, nil
}

type stuckGroup struct{ execs.Group }

func (stuckGroup) Close() error { return errors.New("device or resource busy") }

func TestStartAfterAGroupThatDidNotClose(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	b.cfg.Isolator = &stuckIsolator{made: map[string]bool{}}
	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Stop(); err == nil {
		t.Fatal("stop: want the close error")
	}
	if started, err := b.Start(context.Background(), profile, env, nil); err != nil || !started {
		t.Fatalf("start after a group that did not close: started %v err %v", started, err)
	}
}

func TestChromeArgsProxy(t *testing.T) {
	with := chromeArgs([]string{"PATH=/bin", "HTTPS_PROXY=http://127.0.0.1:3128"}, false)
	if !slices.Contains(with, "--proxy-server=http://127.0.0.1:3128") {
		t.Fatalf("HTTPS_PROXY set: %v", with)
	}
	if args := chromeArgs(nil, true); !slices.Contains(args, "--no-sandbox") {
		t.Errorf("no sandbox: %v", args)
	}
	if fallback := chromeArgs([]string{"HTTP_PROXY=http://127.0.0.1:3128"}, false); !slices.Contains(fallback, "--proxy-server=http://127.0.0.1:3128") {
		t.Errorf("HTTP_PROXY fallback: %v", fallback)
	}
	for _, a := range chromeArgs([]string{"PATH=/bin"}, false) {
		if strings.HasPrefix(a, "--proxy-server") {
			t.Fatalf("no proxy env, got %s", a)
		}
	}
}

func TestAdoptBlankBrowser(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	warm := filepath.Join(t.TempDir(), "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	dest := profile
	if _, err := b.Start(t.Context(), dest, env, &Prep{}); err != nil || runningPID(b) != pid {
		t.Fatalf("adopt: %v", err)
	}
	if _, err := b.Stop(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dest, browsertest.FlushedFile)); err != nil {
		t.Fatal(err)
	}
}

func TestDialServiceRefusesAWarmServiceThatIsStopping(t *testing.T) {
	b, env, _ := newFake(t, browsertest.ModeServe)
	if err := b.Warm(t.Context(), filepath.Join(t.TempDir(), "chrome"), env); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	// A stopped service keeps its listener while Stop waits for it to exit.
	if err := syscall.Kill(pid, syscall.SIGSTOP); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = syscall.Kill(pid, syscall.SIGCONT) }()
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		_, _ = b.Stop()
	}()
	for b.mu.TryLock() {
		b.mu.Unlock()
		time.Sleep(time.Millisecond)
	}
	time.Sleep(100 * time.Millisecond)
	if c, err := b.DialService(t.Context()); err == nil {
		_ = c.Close()
		t.Fatal("dialed a warm service while it stopped")
	}
	_ = syscall.Kill(pid, syscall.SIGCONT)
	<-stopped
}

type failingKills struct {
	execs.Isolator
	fail *atomic.Bool
}

func (f failingKills) NewGroup(id string) (execs.Group, error) {
	g, err := f.Isolator.NewGroup(id)
	return failingKill{g, f.fail}, err
}

type failingKill struct {
	execs.Group
	fail *atomic.Bool
}

func (f failingKill) Kill() error {
	if f.fail.Load() {
		return errors.New("kill failed")
	}
	return f.Group.Kill()
}

func TestAWarmServiceThatFailedToStopStillRefusesDials(t *testing.T) {
	b, env, _ := newFake(t, browsertest.ModeServe)
	fail := &atomic.Bool{}
	b.cfg.Isolator = failingKills{b.cfg.Isolator, fail}
	if err := b.Warm(t.Context(), filepath.Join(t.TempDir(), "chrome"), env); err != nil {
		t.Fatal(err)
	}
	fail.Store(true)
	if _, err := b.Stop(); err == nil {
		t.Fatal("stop reported a stopped service")
	}
	if c, err := b.DialService(t.Context()); err == nil || !strings.Contains(err.Error(), "awaits a profile") {
		if c != nil {
			_ = c.Close()
		}
		t.Fatalf("a warm service that failed to stop took a dial: %v", err)
	}
	fail.Store(false)
	if _, err := b.Stop(); err != nil {
		t.Fatalf("retry the stop: %v", err)
	}
	if b.warm.Load() {
		t.Fatal("the warm guard stayed on after the stop")
	}
}

func TestAFailedWarmThatKeepsItsRunStillRefusesDials(t *testing.T) {
	b, _, _ := newFake(t, browsertest.ModeFail)
	fail := &atomic.Bool{}
	fail.Store(true)
	b.cfg.Isolator = failingKills{b.cfg.Isolator, fail}
	env := []string{browsertest.EnvMode + "=" + browsertest.ModeFail}
	if err := b.Warm(t.Context(), filepath.Join(t.TempDir(), "chrome"), env); err == nil {
		t.Fatal("warm reported a started service")
	}
	if c, err := b.DialService(t.Context()); err == nil || !strings.Contains(err.Error(), "awaits a profile") {
		if c != nil {
			_ = c.Close()
		}
		t.Fatalf("a warm run that failed to stop took a dial: %v", err)
	}
	fail.Store(false)
	if _, err := b.Stop(); err != nil {
		t.Fatalf("retry the stop: %v", err)
	}
}

func TestWarmBrowserWaitsForAdoptionAndKeepsAnExistingProfile(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	warm := filepath.Join(t.TempDir(), "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	pid := runningPID(b)
	if conn, err := b.DialService(t.Context()); err == nil {
		_ = conn.Close()
		t.Fatal("unclaimed template accepted a relay connection")
	}
	if err := os.Mkdir(profile, 0700); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	if runningPID(b) == pid {
		t.Fatal("used the blank profile instead of the saved one")
	}
}

func TestFailedProfileSaveKeepsTheBlankProfile(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root ignores directory permissions")
	}
	b, env, profile := newFake(t, browsertest.ModeServe)
	warm := filepath.Join(t.TempDir(), "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	parent := filepath.Dir(profile)
	if err := os.Chmod(parent, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(parent, 0o700) })
	if _, err := b.Stop(); err == nil {
		t.Fatal("stop reported a saved profile")
	}
	if _, err := os.Stat(filepath.Join(warm, browsertest.FlushedFile)); err != nil {
		t.Fatalf("lost the only profile copy: %v", err)
	}
	if err := os.Chmod(parent, 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Stop(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(profile, browsertest.FlushedFile)); err != nil {
		t.Fatal(err)
	}
}

func TestRestartedDaemonSavesTheAdoptedProfile(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	warm := filepath.Join(dir, "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(warm, "Cookies"), []byte("signed in"), 0o600); err != nil {
		t.Fatal(err)
	}
	// A new daemon process knows nothing about the adoption.
	restarted, _, _ := newFake(t, browsertest.ModeServe)
	if err := restarted.RecoverAdopted(filepath.Join(dir, "chrome")); err != nil {
		t.Fatal(err)
	}
	if got, err := os.ReadFile(filepath.Join(profile, "Cookies")); err != nil || string(got) != "signed in" {
		t.Fatalf("profile not saved: %q %v", got, err)
	}
	if _, err := os.Stat(dir + ".adopted"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("adoption still recorded: %v", err)
	}
	if err := restarted.RecoverAdopted(filepath.Join(dir, "chrome")); err != nil {
		t.Fatal(err)
	}
}

func TestProfileCopyRetryAcceptsOnlyItsOwnCopy(t *testing.T) {
	b, _, profile := newFake(t, browsertest.ModeServe)
	source := filepath.Join(t.TempDir(), "chrome")
	if err := os.MkdirAll(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := b.copyProfile(source, profile, "first"); err != nil {
		t.Fatal(err)
	}
	// The source is gone; a retry of the same copy still succeeds.
	if err := b.copyProfile(source, profile, "first"); err != nil {
		t.Fatalf("retry after a published copy: %v", err)
	}
	if err := os.MkdirAll(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := b.copyProfile(source, profile, "second"); err == nil {
		t.Fatal("accepted a profile that another copy published")
	}
	if _, err := os.Stat(profile + ".tmp.second"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("left the stage of a failed copy: %v", err)
	}
	if _, err := os.Stat(source); err != nil {
		t.Fatalf("removed the source of a failed copy: %v", err)
	}
}

func TestFailedRecoveryStaysPendingUntilStop(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root ignores directory permissions")
	}
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	if err := b.Warm(t.Context(), filepath.Join(dir, "chrome"), env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	restarted, _, _ := newFake(t, browsertest.ModeServe)
	parent := filepath.Dir(profile)
	if err := os.Chmod(parent, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(parent, 0o700) })
	if err := restarted.RecoverAdopted(filepath.Join(dir, "chrome")); err == nil {
		t.Fatal("recovery reported a saved profile")
	}
	if _, err := restarted.Stop(); err == nil {
		t.Fatal("stop dropped the pending profile")
	}
	if err := os.Chmod(parent, 0o700); err != nil {
		t.Fatal(err)
	}
	if _, err := restarted.Stop(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(profile); err != nil {
		t.Fatal(err)
	}
}

func TestDiscardDeletesTheAdoptedProfileWithoutACopy(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	warm := filepath.Join(dir, "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	if stopped, err := b.Discard(); err != nil || !stopped {
		t.Fatalf("discard: %v %v", stopped, err)
	}
	for _, gone := range []string{warm, dir + ".adopted", profile} {
		if _, err := os.Stat(gone); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("%s survived the discard: %v", gone, err)
		}
	}
	if stopped, err := b.Discard(); err != nil || stopped {
		t.Fatalf("second discard: %v %v", stopped, err)
	}
}

func TestDiscardDropsAPendingRecoveredProfile(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root ignores directory permissions")
	}
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	if err := b.Warm(t.Context(), filepath.Join(dir, "chrome"), env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	restarted, _, _ := newFake(t, browsertest.ModeServe)
	parent := filepath.Dir(profile)
	if err := os.Chmod(parent, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(parent, 0o700) })
	// A full disk: the copy fails, and only a discard can clear the profile.
	if err := restarted.RecoverAdopted(filepath.Join(dir, "chrome")); err == nil {
		t.Fatal("recovery reported a saved profile")
	}
	if _, err := restarted.Discard(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(dir, "chrome")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("the pending profile survived the discard: %v", err)
	}
	if _, err := restarted.Stop(); err != nil {
		t.Fatalf("stop after the discard: %v", err)
	}
}

func TestDiscardStopsAProfileThatWasNotAdopted(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	if _, err := b.Start(t.Context(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	if stopped, err := b.Discard(); err != nil || !stopped {
		t.Fatalf("discard: %v %v", stopped, err)
	}
	if _, err := os.Stat(filepath.Join(profile, browsertest.FlushedFile)); err != nil {
		t.Fatalf("Chrome did not close cleanly: %v", err)
	}
}

func TestAdoptionRecordIsOutsideTheBrowserUserDir(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	if err := b.Warm(t.Context(), filepath.Join(dir, "chrome"), env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range entries {
		if e.Name() != "chrome" {
			t.Fatalf("daemon state %s in the browser user's dir", e.Name())
		}
	}
	if _, err := os.Stat(dir + ".adopted"); err != nil {
		t.Fatal(err)
	}
}

func TestRecoveryEndsADiscardThatStoppedBeforeTheRecord(t *testing.T) {
	b, _, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	source := filepath.Join(dir, "chrome")
	// Discard deleted the source, then its daemon stopped.
	if err := os.WriteFile(dir+".adopted", []byte(profile+"\ntoken"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := b.RecoverAdopted(source); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(dir + ".adopted"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("adoption still recorded: %v", err)
	}
	if _, err := b.Stop(); err != nil {
		t.Fatal(err)
	}
}

func TestStopFinishesAnInterruptedDiscard(t *testing.T) {
	b, env, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	warm := filepath.Join(dir, "chrome")
	if err := b.Warm(t.Context(), warm, env); err != nil {
		t.Fatal(err)
	}
	if _, err := b.Start(t.Context(), profile, env, &Prep{}); err != nil {
		t.Fatal(err)
	}
	// A part of the profile that the discard cannot delete yet, as if the
	// daemon stopped in the middle of the delete.
	stuck := filepath.Join(warm, "stuck")
	if err := os.MkdirAll(stuck, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(stuck, "Cookies"), []byte("signed in"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(stuck, 0o500); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(stuck, 0o700) })
	if _, err := b.Discard(); err == nil {
		t.Fatal("discard deleted a profile part it cannot delete")
	}
	if err := os.Chmod(stuck, 0o700); err != nil {
		t.Fatal(err)
	}
	// The discard stays pending: a Stop finishes it and saves nothing.
	if _, err := b.Stop(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(profile); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("stop saved a discarded profile: %v", err)
	}
	if _, err := os.Stat(warm); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("stop kept the discarded source: %v", err)
	}
}

func TestRecoveryFinishesAnInterruptedDiscardOfARestartedDaemon(t *testing.T) {
	_, _, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	warm := filepath.Join(dir, "chrome")
	if err := os.MkdirAll(warm, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(warm, "Cookies"), []byte("signed in"), 0o600); err != nil {
		t.Fatal(err)
	}
	// The daemon stopped in the middle of the delete of a marked discard.
	if err := writeRecord(warm, profile, "token", discardMark); err != nil {
		t.Fatal(err)
	}
	restarted, _, _ := newFake(t, browsertest.ModeServe)
	if err := restarted.RecoverAdopted(warm); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(profile); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("recovery saved a discarded profile: %v", err)
	}
	if _, err := os.Stat(warm); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("recovery kept the discarded source: %v", err)
	}
	if _, err := os.Stat(dir + ".adopted"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("adoption still recorded: %v", err)
	}
}

func TestRecoveryWaitsForACopyThatOutlivedItsDaemon(t *testing.T) {
	b, _, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	source := filepath.Join(dir, "chrome")
	if err := os.Mkdir(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dir+".adopted", []byte(profile+"\ntoken"), 0o600); err != nil {
		t.Fatal(err)
	}
	// The lock of a copy helper whose daemon stopped.
	held, err := os.OpenFile(dir+".lock", os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	if err := syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	if err := b.RecoverAdopted(source); err == nil {
		t.Fatal("recovery copied while an earlier copy ran")
	}
	if _, err := os.Stat(profile + ".tmp.token"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("recovery used the stage of the earlier copy: %v", err)
	}
	if _, err := os.Stat(source); err != nil {
		t.Fatal(err)
	}
	_ = held.Close()
	if _, err := b.Stop(); err != nil {
		t.Fatalf("retry after the earlier copy ended: %v", err)
	}
	if _, err := os.Stat(profile); err != nil {
		t.Fatal(err)
	}
}

func TestDiscardWaitsForACopyThatOutlivedItsDaemon(t *testing.T) {
	b, _, profile := newFake(t, browsertest.ModeServe)
	dir := t.TempDir()
	source := filepath.Join(dir, "chrome")
	if err := os.Mkdir(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dir+".adopted", []byte(profile+"\ntoken"), 0o600); err != nil {
		t.Fatal(err)
	}
	held, err := os.OpenFile(dir+".lock", os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	if err := syscall.Flock(int(held.Fd()), syscall.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	if err := b.RecoverAdopted(source); err == nil {
		t.Fatal("recovery copied while an earlier copy ran")
	}
	if _, err := b.Discard(); err == nil {
		t.Fatal("discard reported success while an earlier copy could still publish")
	}
	if _, err := os.Stat(dir + ".adopted"); err != nil {
		t.Fatalf("discard dropped the pending adoption: %v", err)
	}
	_ = held.Close()
	if _, err := b.Discard(); err != nil {
		t.Fatalf("discard after the earlier copy ended: %v", err)
	}
	for _, gone := range []string{source, dir + ".adopted"} {
		if _, err := os.Stat(gone); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("%s survived the discard: %v", gone, err)
		}
	}
}

func TestDialServiceHonorsTheDeadlineWhileStartRuns(t *testing.T) {
	b, _, _ := newFake(t, browsertest.ModeServe)
	b.mu.Lock()
	defer b.mu.Unlock()
	ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancel()
	done := make(chan error, 1)
	go func() {
		c, err := b.DialService(ctx)
		if c != nil {
			_ = c.Close()
		}
		done <- err
	}()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("dialed with no service")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("DialService waited for the browser lock past its deadline")
	}
}
