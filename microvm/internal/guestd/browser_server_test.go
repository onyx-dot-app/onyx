package guestd

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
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
func browserHarness(t *testing.T, mode string, relay bool) (*harness, string) {
	t.Helper()
	return browserHarnessEnv(t, mode, relay, nil)
}

// browserHarnessEnv is browserHarness with env for the fake service.
func browserHarnessEnv(t *testing.T, mode string, relay bool, env map[string]string) (*harness, string) {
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
	baseEnv := map[string]string{browsertest.EnvMode: mode}
	for k, v := range env {
		baseEnv[k] = v
	}
	h := newHarness(t, execs.Config{}, Config{Browser: b, BrowserRelay: relay, Files: fs, BaseEnv: baseEnv})
	return h, sessions
}

func TestBrowserStartStop(t *testing.T) {
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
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

	launched := func() time.Time {
		fi, err := os.Stat(filepath.Join(sessions, "sbx-1", "chrome", browsertest.LaunchedFile))
		if err != nil {
			t.Fatal(err)
		}
		return fi.ModTime()
	}
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil {
		t.Fatalf("first start: %v", err)
	}
	first := launched()
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil || !launched().Equal(first) {
		t.Fatalf("second start did not keep the service: %v", err)
	}
	if hr, err := c.Health(context.Background(), &pb.HealthRequest{}); err != nil || hr.GetRunningExecutions() != 0 {
		t.Fatalf("the browser counts as an execution: %v %v", hr, err)
	}
	if sr, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{}); err != nil || !sr.GetStopped() {
		t.Fatalf("stop: %v %v", sr, err)
	}
	if sr, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{}); err != nil || sr.GetStopped() {
		t.Fatalf("second stop: %v %v", sr, err)
	}
}

func TestBrowserStartFailed(t *testing.T) {
	h, _ := browserHarness(t, browsertest.ModeFail, true)
	c := h.initialized()
	_, err := c.BrowserStart(keyed(context.Background()), &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"})
	if reason(err) != "BROWSER_START_FAILED" || !strings.Contains(err.Error(), "boom") {
		t.Fatalf("failing service: %v", err)
	}
}

// The browser user gets the profile session, which a restore or the file
// calls may have made with other modes.
func TestBrowserStartProfileSession(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("the adoption of an open profile session needs Linux (RENAME_EXCHANGE)")
	}
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
	c := h.initialized()
	ctx := keyed(context.Background())
	for _, id := range []string{"../x", ""} {
		if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: id}); reason(err) != "INVALID_ARGUMENT" {
			t.Fatalf("profile session %q: %v", id, err)
		}
	}
	if err := os.MkdirAll(filepath.Join(sessions, "sbx-1"), 0o755); err != nil {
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

// A profile session that cannot be a profile (a file) fails before the
// browser of another profile stops.
func TestBrowserStartKeepsTheBrowserForAnInvalidProfile(t *testing.T) {
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
	c := h.initialized()
	ctx := keyed(context.Background())
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"}); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(sessions, "sbx-2"), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-2"}); reason(err) != "BROWSER_START_FAILED" {
		t.Fatalf("a file as the profile session: %v", err)
	}
	if sr, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{}); err != nil || !sr.GetStopped() {
		t.Fatalf("the browser of sbx-1 stopped: %v %v", sr, err)
	}
}

// A chat that uses only the browser has no directory yet: the start makes it
// and a downloads folder that the browser user may write.
func TestBrowserStartChatSession(t *testing.T) {
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
	c := h.initialized()
	ctx := keyed(context.Background())
	for _, chat := range []string{"../x", "sbx-1"} {
		req := &pb.BrowserStartRequest{ProfileSessionId: "sbx-1", ChatSessionId: chat}
		if _, err := c.BrowserStart(ctx, req); reason(err) != "INVALID_ARGUMENT" {
			t.Fatalf("chat session %q: %v", chat, err)
		}
	}
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1", ChatSessionId: "chat-1"}); err != nil {
		t.Fatal(err)
	}
	if fi, err := os.Stat(filepath.Join(sessions, "chat-1", "downloads")); err != nil || fi.Mode().Perm() != 0o775 {
		t.Fatalf("chat downloads folder: %v %v", fi, err)
	}
}

// service_protocol is the one that the running service gives, so a daemon in
// an image with an older service never reports this daemon's protocol. It is
// 0 when the daemon has no relay.
func TestBrowserStartServiceProtocol(t *testing.T) {
	for name, tc := range map[string]struct {
		relay    bool
		protocol string
		want     uint32
	}{
		"relay":                        {relay: true, want: browsertest.Protocol},
		"older service":                {relay: true, protocol: "2", want: 2},
		"service without the protocol": {relay: true, protocol: browsertest.ProtocolNone, want: 0},
		"no relay":                     {},
	} {
		t.Run(name, func(t *testing.T) {
			h, _ := browserHarnessEnv(t, browsertest.ModeServe, tc.relay, map[string]string{browsertest.EnvProtocol: tc.protocol})
			c := h.initialized()
			// Health gives the image's protocol before a start, so a caller
			// can refuse an older daemon before it restores a profile.
			image := uint32(0)
			if tc.relay {
				image = browser.ServiceProtocol
			}
			if hr, err := c.Health(context.Background(), &pb.HealthRequest{}); err != nil || hr.GetBrowserServiceProtocol() != image {
				t.Fatalf("health browser protocol %d, want %d (err %v)", hr.GetBrowserServiceProtocol(), image, err)
			}
			resp, err := c.BrowserStart(keyed(context.Background()), &pb.BrowserStartRequest{ProfileSessionId: "sbx-1"})
			if err != nil || resp.GetServiceProtocol() != tc.want {
				t.Fatalf("service protocol %d, want %d (err %v)", resp.GetServiceProtocol(), tc.want, err)
			}
		})
	}
}

// An upload goes to the browser as a private copy that the daemon makes: the
// browser user never opens a chat file itself, and never gets the profile.
func TestBrowserStageUpload(t *testing.T) {
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
	c := h.initialized()
	ctx := keyed(context.Background())
	if _, err := c.BrowserStart(ctx, &pb.BrowserStartRequest{ProfileSessionId: "sbx-1", ChatSessionId: "chat-1"}); err != nil {
		t.Fatal(err)
	}
	chat := filepath.Join(sessions, "chat-1")
	if err := os.WriteFile(filepath.Join(chat, "private.pdf"), []byte("pdf"), 0o600); err != nil {
		t.Fatal(err)
	}
	resp, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: []string{"private.pdf"}})
	if err != nil {
		t.Fatal(err)
	}
	if len(resp.GetPaths()) != 1 || filepath.Base(resp.GetPaths()[0]) != "private.pdf" {
		t.Fatalf("paths %v", resp.GetPaths())
	}
	staged := resp.GetPaths()[0]
	if b, err := os.ReadFile(staged); err != nil || string(b) != "pdf" {
		t.Fatalf("staged %q %v", b, err)
	}
	stage := filepath.Dir(filepath.Dir(staged))
	if fi, err := os.Stat(stage); err != nil || fi.Mode().Perm() != 0o700 {
		t.Fatalf("stage dir: %v %v", fi, err)
	}
	// The service takes a stage only for the chat in its path.
	if chatDir := filepath.Dir(stage); filepath.Base(chatDir) != "chat-1" || filepath.Base(filepath.Dir(chatDir)) != "uploads" {
		t.Fatalf("stage %s is not in the chat's folder of the uploads", stage)
	}
	for name, req := range map[string]*pb.BrowserStageUploadRequest{
		"profile": {ChatSessionId: "sbx-1", Paths: []string{"chrome/" + browsertest.LaunchedFile}},
		"outside": {ChatSessionId: "chat-1", Paths: []string{"../sbx-1/chrome/" + browsertest.LaunchedFile}},
		"no path": {ChatSessionId: "chat-1"},
	} {
		if _, err := c.BrowserStageUpload(ctx, req); reason(err) != "INVALID_ARGUMENT" {
			t.Fatalf("%s: %v", name, err)
		}
	}
	if err := os.Symlink(filepath.Join(sessions, "sbx-1", "chrome", browsertest.LaunchedFile), filepath.Join(chat, "link")); err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: []string{"link"}}); reason(err) != "INVALID_ARGUMENT" {
		t.Fatalf("link to the profile: %v", err)
	}
	big, err := os.Create(filepath.Join(chat, "big.bin"))
	if err != nil {
		t.Fatal(err)
	}
	if err := errors.Join(big.Truncate(browser.UploadMaxBytes+1), big.Close()); err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: []string{"big.bin"}}); reason(err) != "LIMIT_EXCEEDED" {
		t.Fatalf("over the cap: %v", err)
	}
	// Waiting stages that fill their space refuse a new stage of any size.
	waiting, err := os.Create(filepath.Join(stage, "waiting.bin"))
	if err != nil {
		t.Fatal(err)
	}
	if err := errors.Join(waiting.Truncate(browser.UploadsMaxBytes), waiting.Close()); err != nil {
		t.Fatal(err)
	}
	if _, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: []string{"private.pdf"}}); reason(err) != "LIMIT_EXCEEDED" {
		t.Fatalf("full stages: %v", err)
	}
	if err := os.Remove(filepath.Join(stage, "waiting.bin")); err != nil {
		t.Fatal(err)
	}
	// One upload has at most UploadMaxFiles files, and the waiting stages
	// leave room for its entries.
	many := make([]string, browser.UploadMaxFiles+1)
	for i := range many {
		many[i] = "private.pdf"
	}
	if _, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: many}); reason(err) != "LIMIT_EXCEEDED" {
		t.Fatalf("too many files: %v", err)
	}
	for i := range browser.UploadsMaxEntries {
		if err := os.WriteFile(filepath.Join(stage, fmt.Sprintf("empty-%d", i)), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := c.BrowserStageUpload(ctx, &pb.BrowserStageUploadRequest{ChatSessionId: "chat-1", Paths: []string{"private.pdf"}}); reason(err) != "LIMIT_EXCEEDED" {
		t.Fatalf("too many waiting entries: %v", err)
	}
}

// A restore of the profile session makes it private to the browser user
// before it writes a file.
func TestRestoreSessionBrowserProfile(t *testing.T) {
	restoreProfile(t, "sbx-1", true)
}

// A node agent that drops browser_profile from the header does not make the
// profile a command file: the session named by the Init sandbox ID is the
// profile.
func TestRestoreSessionOfTheSandboxIDIsTheProfile(t *testing.T) {
	restoreProfile(t, initReq().GetSandboxId(), false)
}

func restoreProfile(t *testing.T, id string, flag bool) {
	t.Helper()
	h, sessions := browserHarness(t, browsertest.ModeServe, true)
	c := h.initialized()
	ctx := keyed(context.Background())
	if err := os.MkdirAll(filepath.Join(sessions, "chat-1", "attachments"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(sessions, "chat-1", "attachments", "Cookies"), []byte("c"), 0o644); err != nil {
		t.Fatal(err)
	}
	cs, err := c.CaptureSession(ctx, &pb.CaptureSessionRequest{SessionId: "chat-1"})
	if err != nil {
		t.Fatal(err)
	}
	var archive []byte
	for {
		m, err := cs.Recv()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		archive = append(archive, m.GetData()...)
	}
	rr, err := c.RestoreSession(ctx)
	if err != nil {
		t.Fatal(err)
	}
	_ = rr.Send(&pb.RestoreSessionRequest{Part: &pb.RestoreSessionRequest_Header{Header: &pb.RestoreSessionHeader{
		SessionId: id, SizeBytes: int64(len(archive)), Sha256: hexSum(archive), BrowserProfile: flag,
	}}})
	_ = rr.Send(&pb.RestoreSessionRequest{Part: &pb.RestoreSessionRequest_Data{Data: archive}})
	if _, err := rr.CloseAndRecv(); err != nil {
		t.Fatal(err)
	}
	for p, want := range map[string]os.FileMode{id: 0o700, id + "/attachments/Cookies": 0o600} {
		if fi, err := os.Stat(filepath.Join(sessions, p)); err != nil || fi.Mode().Perm() != want {
			t.Fatalf("%s: %v %v, want %v", p, fi, err, want)
		}
	}
}
