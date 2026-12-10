package guestd

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browsertest"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/files"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

func TestMain(m *testing.M) {
	browsertest.Main()
	os.Exit(m.Run())
}

// browserHarness serves a Browser of fake services, with sessions in a temp
// dir. The browser user is the test user, so the profile chown works.
func browserHarness(t *testing.T, relay bool, env map[string]string) (*harness, string) {
	t.Helper()
	sessions := filepath.Join(t.TempDir(), "sessions")
	fs, err := files.New(files.Config{SessionsRoot: sessions})
	if err != nil {
		t.Fatal(err)
	}
	dir, err := os.MkdirTemp("", "ob")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	b := browser.New(browser.Config{
		ServiceScript: browsertest.ServiceScript, Node: browsertest.Binary(t), SocketDir: filepath.Join(dir, "run"),
		Isolator: execs.ProcessGroups{}, StartTimeout: 10 * time.Second,
		Credential: &syscall.Credential{Uid: uint32(os.Getuid()), Gid: uint32(os.Getgid()), NoSetGroups: true},
	})
	t.Cleanup(func() { _, _ = b.Stop() })
	return newHarness(t, execs.Config{}, Config{Browser: b, BrowserRelay: relay, Files: fs, BaseEnv: env}), sessions
}

func TestBrowserStartStop(t *testing.T) {
	h, sessions := browserHarness(t, true, nil)
	c, _ := h.client()
	if _, err := c.SetKey(context.Background(), &pb.SetKeyRequest{Key: testKey}); err != nil {
		t.Fatal(err)
	}
	ctx := keyed(context.Background())
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); reason(err) != "NOT_INITIALIZED" {
		t.Fatalf("browser start before Init: %v", err)
	}
	if _, err := c.Init(ctx, initReq()); err != nil {
		t.Fatal(err)
	}
	launched := filepath.Join(sessions, "sbx-1", "chrome", browsertest.LaunchedFile)
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil {
		t.Fatalf("first start: %v", err)
	}
	first, err := os.Stat(launched)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil {
		t.Fatal(err)
	}
	if again, err := os.Stat(launched); err != nil || !again.ModTime().Equal(first.ModTime()) {
		t.Fatalf("second start did not keep the service: %v", err)
	}
	if hr, err := c.Health(context.Background(), &pb.HealthRequest{}); err != nil || hr.GetRunningExecutions() != 0 {
		t.Fatalf("the browser counts as an execution: %v %v", hr, err)
	}
	if sr, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{}); err != nil || !sr.GetStopped() {
		t.Fatalf("stop: %v %v", sr, err)
	}
	if _, err := os.Stat(filepath.Join(sessions, "sbx-1", "chrome", browsertest.FlushedFile)); err != nil {
		t.Fatalf("stop did not flush the profile: %v", err)
	}
	if sr, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{}); err != nil || sr.GetStopped() {
		t.Fatalf("second stop: %v %v", sr, err)
	}
}

func TestBrowserStartFailed(t *testing.T) {
	h, _ := browserHarness(t, true, map[string]string{browsertest.EnvServiceMode: browsertest.ServiceFail})
	c := h.initialized()
	_, err := c.BrowserStart(keyed(context.Background()), &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"})
	if reason(err) != "BROWSER_START_FAILED" || !strings.Contains(err.Error(), "service boom") {
		t.Fatalf("failing service: %v", err)
	}
}

// The browser user gets the profile session, which the restore or the file
// calls may have made with other owners and modes.
func TestBrowserStartProfileSession(t *testing.T) {
	h, sessions := browserHarness(t, true, nil)
	c := h.initialized()
	ctx := keyed(context.Background())
	for _, id := range []string{"../x", ""} {
		if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: id}); reason(err) != "INVALID_ARGUMENT" {
			t.Fatalf("profile session %q: %v", id, err)
		}
	}
	if err := os.MkdirAll(filepath.Join(sessions, "sbx-1", "chrome", "Default"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(sessions, "sbx-1"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(sessions, "sbx-1", "chrome", browsertest.LaunchedFile)); err != nil {
		t.Fatalf("the service does not use the session profile: %v", err)
	}
	if fi, err := os.Stat(filepath.Join(sessions, "sbx-1")); err != nil || fi.Mode().Perm() != 0o700 {
		t.Fatalf("profile session dir: %v %v", fi, err)
	}
}

// service_protocol tells a client that port 3011 serves the service. It is
// 0 when the daemon has no relay.
func TestBrowserStartServiceProtocol(t *testing.T) {
	for name, tc := range map[string]struct {
		relay bool
		want  uint32
	}{
		"relay":    {relay: true, want: browser.ServiceProtocol},
		"no relay": {},
	} {
		t.Run(name, func(t *testing.T) {
			h, _ := browserHarness(t, tc.relay, nil)
			c := h.initialized()
			resp, err := c.BrowserStart(keyed(context.Background()), &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"})
			if err != nil || resp.GetServiceProtocol() != tc.want {
				t.Fatalf("service protocol %d, want %d (err %v)", resp.GetServiceProtocol(), tc.want, err)
			}
		})
	}
}
