//go:build kvm && linux

package kvmtest

import (
	"context"
	"net"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browsertest"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

func TestRuntimeImageKVM(t *testing.T) {
	if os.Getenv("KVM_RUNTIME_IMAGE") != "1" {
		t.Skip("set KVM_RUNTIME_IMAGE=1 with a craft-runtime rootfs")
	}
	e := loadEnv(t)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	v := bootVM(t, e, "runtime-image", "")
	if _, err := waitHealth(ctx, v); err != nil {
		t.Fatalf("health: %v\n%s", err, v.console())
	}
	c, _ := client(t, v)
	key := randHex(32)
	if _, err := keyInit(ctx, c, key, initRequest("runtime-image")); err != nil {
		t.Fatal(err)
	}
	result, err := run(keyed(ctx, key), c, &pb.Command{Argv: []string{"/opt/onyx/check-runtime"}})
	t.Logf("stdout:\n%s\nstderr:\n%s", result.stdout, result.stderr)
	if err != nil || result.res.GetCompletion() != pb.Completion_EXITED || result.res.GetExitCode() != 0 || !strings.Contains(result.stdout, "Craft runtime smoke checks passed.") {
		t.Fatalf("runtime image check: error=%v result=%v", err, result.res)
	}
	checkBrowserOutlivesCommands(keyed(ctx, key), t, c, v)
}

// checkBrowserOutlivesCommands also checks the browser service: calls
// through the vsock relay answer, Chrome runs as the browser user with no
// TCP listener, and a repeat start keeps Chrome and its tabs.
func checkBrowserOutlivesCommands(ctx context.Context, t *testing.T, c pb.SandboxdClient, v *vm) {
	t.Helper()
	const profileSession = "0b7c6f9e-4a1d-4d2b-9a57-3f1e2c8d9a10"
	const chat = "5f0e3c1a-8b2d-4e6f-9a1b-2c3d4e5f6a7b"
	req := &pb.BrowserStartRequest{ProfileSessionId: profileSession}
	if resp, err := c.BrowserStart(ctx, req); err != nil || resp.GetServiceProtocol() != browser.ServiceProtocol {
		t.Fatalf("browser start: %v %v", resp, err)
	}
	serviceCall(ctx, t, v, chat, "open", map[string]any{"url": "about:blank"})
	owners, err := run(ctx, c, sh(`ps -o uid= -C chrome | tr -d ' ' | sort -u; stat -c '%U %a' /home/onyx/workspaces/`+profileSession+`
awk 'FNR > 1 && $4 == "0A" { print $8 }' /proc/net/tcp /proc/net/tcp6 | grep -cx 900`))
	if want := "900\nonyx-browser 700\n0\n"; err != nil || owners.stdout != want {
		t.Fatalf("chrome processes, profile and listeners: %v %q, want %q", err, owners.stdout, want)
	}
	tabKept := func(when string) {
		res := serviceCall(ctx, t, v, chat, "status", nil)
		if tabs, _ := res["tabs"].([]any); len(tabs) != 1 {
			t.Fatalf("the tab is gone %s: %v", when, res)
		}
	}
	tabKept("after the command")
	health, err := c.Health(ctx, &pb.HealthRequest{})
	if err != nil || health.GetRunningExecutions() != 0 {
		t.Fatalf("the browser counts as an execution: %v %v", health, err)
	}
	if _, err := c.BrowserStart(ctx, req); err != nil {
		t.Fatalf("repeat browser start: %v", err)
	}
	tabKept("after a repeat start")
	stopped, err := c.BrowserStop(ctx, &pb.BrowserStopRequest{})
	if err != nil || !stopped.GetStopped() {
		t.Fatalf("browser stop: %v %v", stopped, err)
	}
	conn, err := dialVsock(ctx, v.vsock(), browser.RelayPort)
	if err == nil {
		_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
		_, err = conn.Read(make([]byte, 1))
		_ = conn.Close()
		if ne, ok := err.(net.Error); err == nil || ok && ne.Timeout() {
			t.Fatalf("relay with no service: read %v, want a closed connection", err)
		}
	}
}

// serviceCall makes one browser service call through the vsock relay and
// returns its result.
func serviceCall(ctx context.Context, t *testing.T, v *vm, chat, method string, params map[string]any) map[string]any {
	t.Helper()
	conn, err := dialVsock(ctx, v.vsock(), browser.RelayPort)
	if err != nil {
		t.Fatalf("dial the browser relay: %v", err)
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(60 * time.Second))
	if params == nil {
		params = map[string]any{}
	}
	if err := browsertest.WriteJSON(conn, map[string]any{"op": "call", "chat": chat, "method": method, "params": params}); err != nil {
		t.Fatal(err)
	}
	var res struct {
		OK     bool           `json:"ok"`
		Result map[string]any `json:"result"`
		Error  any            `json:"error"`
	}
	if err := browsertest.ReadJSON(conn, &res); err != nil || !res.OK {
		t.Fatalf("browser %s: %+v %v", method, res, err)
	}
	return res.Result
}
