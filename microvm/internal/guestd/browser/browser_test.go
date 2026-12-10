package browser

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"os"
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

func TestMain(m *testing.M) {
	browsertest.Main()
	os.Exit(m.Run())
}

func shortDir(t *testing.T) string {
	t.Helper()
	d, err := os.MkdirTemp("", "ob")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(d) })
	return d
}

// newFake returns a Browser of fake services, their env and a profile dir.
func newFake(t *testing.T) (*Browser, []string, string) {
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
	return b, []string{"HOME=/home/sandbox", "HTTPS_PROXY=http://127.0.0.1:3128"}, filepath.Join(t.TempDir(), "chrome")
}

func status(t *testing.T, conn net.Conn) browsertest.Status {
	t.Helper()
	_ = conn.SetDeadline(time.Now().Add(5 * time.Second))
	if err := browsertest.WriteJSON(conn, map[string]any{"op": "call", "chat": "c", "method": "status", "params": map[string]any{}}); err != nil {
		t.Fatal(err)
	}
	var res struct {
		OK     bool               `json:"ok"`
		Result browsertest.Status `json:"result"`
	}
	if err := browsertest.ReadJSON(conn, &res); err != nil || !res.OK {
		t.Fatalf("status: %+v %v", res, err)
	}
	return res.Result
}

func dialStatus(t *testing.T, b *Browser) browsertest.Status {
	t.Helper()
	conn, err := b.DialService(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	return status(t, conn)
}

func servicePID(b *Browser) int {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run == nil || b.run.exited() {
		return 0
	}
	return b.run.pid
}

func alive(pid int) bool {
	return pid > 0 && syscall.Kill(pid, 0) == nil
}

func TestStartPassesTheChromeSettings(t *testing.T) {
	b, env, profile := newFake(t)
	if started, err := b.Start(context.Background(), profile, env, nil); err != nil || !started {
		t.Fatalf("start: %v %v", started, err)
	}
	fi, err := os.Stat(b.cfg.SocketDir)
	if err != nil || fi.Mode().Perm() != 0o700 {
		t.Fatalf("socket dir: %v %v", fi, err)
	}
	st := dialStatus(t, b)
	if st.Profile != profile || st.Binary != "/opt/chrome/chrome" || st.SessionsRoot != "/sessions" || st.Home != "/home/onyx-browser" {
		t.Fatalf("status: %+v", st)
	}
	if !slices.Contains(st.Args, "--proxy-server=http://127.0.0.1:3128") {
		t.Fatalf("chrome args: %v", st.Args)
	}
	for _, a := range st.Args {
		if strings.HasPrefix(a, "--remote-debugging") || strings.HasPrefix(a, "--user-data-dir") || a == "--no-sandbox" {
			t.Fatalf("chrome arg %s", a)
		}
	}
}

func TestStartReusesAndRelaunches(t *testing.T) {
	b, env, profile := newFake(t)
	ctx := context.Background()
	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := servicePID(b)
	if started, err := b.Start(ctx, profile, env, nil); err != nil || started || servicePID(b) != pid {
		t.Fatalf("second start: started %v err %v", started, err)
	}
	for name, breakService := range map[string]func(){
		"killed": func() {
			_ = syscall.Kill(servicePID(b), syscall.SIGKILL)
			for alive(pid) {
				time.Sleep(10 * time.Millisecond)
			}
		},
		"socket removed": func() { _ = os.Remove(b.SocketPath()) },
	} {
		pid = servicePID(b)
		breakService()
		if started, err := b.Start(ctx, profile, env, nil); err != nil || !started {
			t.Fatalf("%s: start: started %v err %v", name, started, err)
		}
		if now := servicePID(b); now == 0 || now == pid || alive(pid) {
			t.Fatalf("%s: service %d -> %d (old alive %v)", name, pid, now, alive(pid))
		}
		if st := dialStatus(t, b); st.PID != servicePID(b) {
			t.Fatalf("%s: status %+v", name, st)
		}
	}
}

func TestStopFlushesTheProfile(t *testing.T) {
	b, env, profile := newFake(t)
	if stopped, err := b.Stop(); err != nil || stopped {
		t.Fatalf("stop with no browser: %v %v", stopped, err)
	}
	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := servicePID(b)
	if stopped, err := b.Stop(); err != nil || !stopped {
		t.Fatalf("stop: %v %v", stopped, err)
	}
	if alive(pid) {
		t.Fatal("the service outlived Stop")
	}
	if _, err := os.Stat(filepath.Join(profile, browsertest.FlushedFile)); err != nil {
		t.Fatalf("Stop did not let the service close Chrome cleanly: %v", err)
	}
	if _, err := b.DialService(context.Background()); err == nil {
		t.Fatal("dial after Stop worked")
	}
	if stopped, err := b.Stop(); err != nil || stopped {
		t.Fatalf("second stop: %v %v", stopped, err)
	}
}

func TestStartFailureHasStderr(t *testing.T) {
	b, env, profile := newFake(t)
	bad := append(slices.Clone(env), browsertest.EnvServiceMode+"="+browsertest.ServiceFail)
	if _, err := b.Start(context.Background(), profile, bad, nil); err == nil || !strings.Contains(err.Error(), "service boom") {
		t.Fatalf("start of a failing service: %v", err)
	}
	if stopped, _ := b.Stop(); stopped {
		t.Fatal("a failed start left a browser")
	}
}

func TestPrepareRunsBeforeEachLaunch(t *testing.T) {
	b, env, profile := newFake(t)
	ctx := context.Background()
	calls := 0
	prepare := func() error {
		calls++
		if _, err := os.Stat(filepath.Join(profile, browsertest.LaunchedFile)); err == nil && servicePID(b) != 0 {
			return errors.New("prepare ran while the service runs")
		}
		return nil
	}
	for range 2 {
		if _, err := b.Start(ctx, profile, env, prepare); err != nil {
			t.Fatal(err)
		}
	}
	if calls != 1 {
		t.Fatalf("prepare ran %d times for one launch", calls)
	}
	failing := func() error { return errors.New("no owner") }
	other := filepath.Join(t.TempDir(), "chrome")
	if _, err := b.Start(ctx, other, env, failing); err == nil || !strings.Contains(err.Error(), "no owner") {
		t.Fatalf("start with a failed prepare: %v", err)
	}
	if _, err := os.Stat(filepath.Join(other, browsertest.LaunchedFile)); err == nil {
		t.Fatal("the service started after a failed prepare")
	}
}

func TestCanceledStartKeepsTheBrowser(t *testing.T) {
	b, env, profile := newFake(t)
	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	pid := servicePID(b)
	if err := os.Remove(b.SocketPath()); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := b.Start(ctx, profile, env, nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled start: %v", err)
	}
	if servicePID(b) != pid {
		t.Fatal("a canceled start stopped the running browser")
	}
}

func TestProfileChangeRestarts(t *testing.T) {
	b, env, _ := newFake(t)
	ctx := context.Background()
	a := filepath.Join(t.TempDir(), "a", "chrome")
	if started, err := b.Start(ctx, a, env, nil); err != nil || !started {
		t.Fatalf("start a: %v %v", started, err)
	}
	pid := servicePID(b)
	c := filepath.Join(t.TempDir(), "c", "chrome")
	if started, err := b.Start(ctx, c, env, nil); err != nil || !started || servicePID(b) == pid {
		t.Fatalf("start c: %v %v", started, err)
	}
	if _, err := os.Stat(filepath.Join(a, browsertest.FlushedFile)); err != nil {
		t.Fatalf("the profile change did not close Chrome cleanly: %v", err)
	}
	if st := dialStatus(t, b); st.Profile != c {
		t.Fatalf("profile %s, want %s", st.Profile, c)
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
	b, env, profile := newFake(t)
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

func TestExitedServiceIsLogged(t *testing.T) {
	b, env, profile := newFake(t)
	var logs bytes.Buffer
	b.cfg.Log = slog.New(slog.NewTextHandler(&logs, nil))
	ctx := context.Background()
	if _, err := b.Start(ctx, profile, env, nil); err != nil {
		t.Fatal(err)
	}
	b.mu.Lock()
	pid, done := b.run.pid, b.run.done
	b.mu.Unlock()
	if err := syscall.Kill(pid, syscall.SIGKILL); err != nil {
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
	if want := `msg="browser service exited" pid=` + strconv.Itoa(pid); !strings.Contains(logs.String(), want) {
		t.Fatalf("log has no %q:\n%s", want, logs.String())
	}
}

func TestChromeArgs(t *testing.T) {
	if with := chromeArgs([]string{"PATH=/bin", "HTTPS_PROXY=http://127.0.0.1:3128"}, false); !slices.Contains(with, "--proxy-server=http://127.0.0.1:3128") {
		t.Fatalf("HTTPS_PROXY set: %v", with)
	}
	if fallback := chromeArgs([]string{"HTTP_PROXY=http://127.0.0.1:3128"}, false); !slices.Contains(fallback, "--proxy-server=http://127.0.0.1:3128") {
		t.Errorf("HTTP_PROXY fallback: %v", fallback)
	}
	if args := chromeArgs(nil, true); !slices.Contains(args, "--no-sandbox") {
		t.Errorf("no sandbox: %v", args)
	}
	for _, a := range chromeArgs([]string{"PATH=/bin"}, false) {
		if strings.HasPrefix(a, "--proxy-server") {
			t.Fatalf("no proxy env, got %s", a)
		}
	}
}

func TestNewDefaults(t *testing.T) {
	b := New(Config{})
	if b.cfg.Node != DefaultNode || b.cfg.ServiceScript != DefaultServiceScript || b.cfg.Binary != DefaultBinary {
		t.Fatalf("defaults: %+v", b.cfg)
	}
}

func TestRelay(t *testing.T) {
	b, env, profile := newFake(t)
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

	if _, err := b.Start(context.Background(), profile, env, nil); err != nil {
		t.Fatal(err)
	}
	conn, err = net.Dial("unix", ln.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	if st := status(t, conn); st.PID != servicePID(b) {
		t.Fatalf("status through the relay: %+v", st)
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
		t.Fatalf("dial a listener of the browser user: %v", err)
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
