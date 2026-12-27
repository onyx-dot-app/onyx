package browser

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/egressrelay"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browsertest"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
)

func shortDir(t *testing.T) string {
	t.Helper()
	d, err := os.MkdirTemp("", "ob")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(d) })
	return d
}

func newServiceFake(t *testing.T) (*Browser, []string, string) {
	t.Helper()
	return newFake(t, browsertest.ModeServe)
}

type statusResult struct {
	OK     bool `json:"ok"`
	Result struct {
		Method       string   `json:"method"`
		Profile      string   `json:"profile"`
		Binary       string   `json:"binary"`
		Args         []string `json:"args"`
		Home         string   `json:"home"`
		SessionsRoot string   `json:"sessionsRoot"`
		PID          int      `json:"pid"`
	} `json:"result"`
}

func callStatus(t *testing.T, conn net.Conn) statusResult {
	t.Helper()
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
	if err := browsertest.WriteJSON(conn, map[string]any{"op": "call", "chat": "c", "method": "status", "params": map[string]any{}}); err != nil {
		t.Fatal(err)
	}
	var res statusResult
	if err := browsertest.ReadJSON(conn, &res); err != nil {
		t.Fatal(err)
	}
	return res
}

func servicePID(b *Browser) int {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run == nil {
		return 0
	}
	return b.run.pid
}

func alive(pid int) bool {
	return pid > 0 && syscall.Kill(pid, 0) == nil
}

func TestServiceStartsWithChrome(t *testing.T) {
	b, env, profile := newServiceFake(t)
	ctx := context.Background()
	started, err := b.Start(ctx, profile, env, nil)
	if err != nil || !started {
		t.Fatalf("start: started %v err %v", started, err)
	}
	fi, err := os.Stat(b.cfg.SocketDir)
	if err != nil || fi.Mode().Perm() != 0o700 {
		t.Fatalf("socket dir: %v %v", fi, err)
	}
	conn, err := b.DialService(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	res := callStatus(t, conn)
	r := res.Result
	if !res.OK || r.Method != "status" || r.Profile != profile || r.Binary != "/opt/chrome/chrome" || r.SessionsRoot != "/sessions" ||
		r.Home != "/home/onyx-browser" || !slices.Contains(r.Args, "--proxy-server=http://127.0.0.1:3128") {
		t.Fatalf("status answer: %+v", res)
	}
	for _, a := range r.Args {
		if strings.HasPrefix(a, "--remote-debugging") || strings.HasPrefix(a, "--user-data-dir") || a == "--no-sandbox" {
			t.Fatalf("chrome arg %s", a)
		}
	}

	svc := servicePID(b)
	if started, err := b.Start(ctx, profile, env, nil); err != nil || started || servicePID(b) != svc {
		t.Fatalf("repeat start: started %v err %v", started, err)
	}

	if stopped, err := b.Stop(); err != nil || !stopped {
		t.Fatalf("stop: %v %v", stopped, err)
	}
	if alive(svc) {
		t.Fatal("the service outlived Stop")
	}
	if _, err := b.DialService(ctx); err == nil {
		t.Fatal("dial after Stop worked")
	}
}

// A service that exited, or whose socket no longer accepts (a command
// removed it, or its listener died), is started again.
func TestBrokenServiceRestarts(t *testing.T) {
	for name, breakService := range map[string]func(t *testing.T, b *Browser, svc int){
		"killed": func(t *testing.T, _ *Browser, svc int) {
			if err := syscall.Kill(svc, syscall.SIGKILL); err != nil {
				t.Fatal(err)
			}
			for alive(svc) {
				time.Sleep(10 * time.Millisecond)
			}
		},
		"socket removed": func(t *testing.T, b *Browser, _ int) {
			if err := os.Remove(b.SocketPath()); err != nil {
				t.Fatal(err)
			}
		},
	} {
		t.Run(name, func(t *testing.T) {
			b, env, profile := newServiceFake(t)
			ctx := context.Background()
			if _, err := b.Start(ctx, profile, env, nil); err != nil {
				t.Fatal(err)
			}
			svc := servicePID(b)
			breakService(t, b, svc)
			if started, err := b.Start(ctx, profile, env, nil); err != nil || !started {
				t.Fatalf("restart: started %v err %v", started, err)
			}
			if servicePID(b) == svc || alive(svc) {
				t.Fatalf("service %d->%d (old alive %v)", svc, servicePID(b), alive(svc))
			}
			conn, err := b.DialService(ctx)
			if err != nil {
				t.Fatalf("dial after the restart: %v", err)
			}
			defer func() { _ = conn.Close() }()
			if res := callStatus(t, conn); !res.OK || res.Result.PID != servicePID(b) {
				t.Fatalf("status: %+v", res)
			}
		})
	}
}

func TestProfileChangeRestartsChrome(t *testing.T) {
	b, env, _ := newServiceFake(t)
	ctx := context.Background()
	a := filepath.Join(t.TempDir(), "a", "chrome")
	if started, err := b.Start(ctx, a, env, nil); err != nil || !started {
		t.Fatalf("start a: %v %v", started, err)
	}
	chrome := runningPID(b)
	c := filepath.Join(t.TempDir(), "c", "chrome")
	if started, err := b.Start(ctx, c, env, nil); err != nil || !started || runningPID(b) == chrome {
		t.Fatalf("start c: %v %v", started, err)
	}
	if _, err := os.Stat(filepath.Join(a, browsertest.FlushedFile)); err != nil {
		t.Fatalf("the profile change did not close Chrome cleanly: %v", err)
	}
	if _, err := os.Stat(filepath.Join(c, browsertest.LaunchedFile)); err != nil {
		t.Fatalf("chrome does not use the new profile: %v", err)
	}
}

func TestRelay(t *testing.T) {
	b, env, profile := newServiceFake(t)
	ctx := context.Background()
	ln, err := net.Listen("unix", filepath.Join(shortDir(t), "relay.sock"))
	if err != nil {
		t.Fatal(err)
	}
	r := &egressrelay.Relay{Dial: b.DialService}
	go func() { _ = r.Serve(ln) }()
	t.Cleanup(func() { _ = ln.Close() })

	conn, err := net.Dial("unix", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := conn.Read(make([]byte, 1)); err != io.EOF {
		t.Fatalf("read with no service: %v", err)
	}
	_ = conn.Close()

	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	conn, err = net.Dial("unix", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	if res := callStatus(t, conn); !res.OK || res.Result.PID != servicePID(b) {
		t.Fatalf("status through the relay: %+v", res)
	}
}

// stopLocked must not signal a service that already exited: its PID may now
// belong to another process.
func TestStopServiceSkipsAnExitedService(t *testing.T) {
	other := exec.Command("sleep", "100")
	other.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := other.Start(); err != nil {
		t.Fatal(err)
	}
	exited := make(chan struct{})
	go func() { _ = other.Wait(); close(exited) }()
	t.Cleanup(func() { _ = other.Process.Kill(); <-exited })
	done := make(chan struct{})
	close(done)
	g, _ := execs.ProcessGroups{}.NewGroup("exited")
	b := &Browser{run: &running{proc: proc{pid: other.Process.Pid, done: done, stderr: &tail{max: 1}}, group: g}}
	if err := b.stopLocked(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-exited:
		t.Fatal("stopLocked signaled the process that reused the PID of an exited service")
	case <-time.After(200 * time.Millisecond):
	}
}

func TestExitedServiceIsLogged(t *testing.T) {
	b, env, profile := newServiceFake(t)
	var logs bytes.Buffer
	b.cfg.Log = slog.New(slog.NewTextHandler(&logs, nil))
	ctx := context.Background()
	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	b.mu.Lock()
	svc, done := b.run.pid, b.run.done
	b.mu.Unlock()
	if err := syscall.Kill(svc, syscall.SIGKILL); err != nil {
		t.Fatal(err)
	}
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("the killed service did not exit")
	}
	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	if want := `msg="browser service exited" pid=` + strconv.Itoa(svc); !strings.Contains(logs.String(), want) {
		t.Fatalf("log has no %q:\n%s", want, logs.String())
	}
}

// The root daemon must not connect to a socket of a user other than the
// browser user, for example one that a command put in place of the service.
func TestDialServiceRefusesAListenerOfAnotherUser(t *testing.T) {
	b := New(Config{SocketDir: shortDir(t)})
	ln, err := net.Listen("unix", b.SocketPath())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			_ = c.Close()
		}
	}()
	ctx := context.Background()
	c, err := b.DialService(ctx)
	if err != nil {
		t.Fatalf("dial a listener of the service user: %v", err)
	}
	_ = c.Close()
	if runtime.GOOS != "linux" {
		t.Skip("peer credentials are checked only on Linux")
	}
	b.cfg.Credential = &syscall.Credential{Uid: uint32(os.Geteuid()) + 1}
	if c, err := b.DialService(ctx); err == nil || !strings.Contains(err.Error(), "uid") {
		if c != nil {
			_ = c.Close()
		}
		t.Fatalf("dial a listener of another user: %v", err)
	}
}
