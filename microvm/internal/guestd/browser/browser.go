// Package browser runs the browser service of a guest VM. The service
// launches the one long-lived headless Chrome itself and talks to it over a
// pipe, so Chrome opens no DevTools port. The daemon owns the service and
// Chrome, outside the per-execution cgroups, so they outlive the command
// that asked for them. Clients reach the service over its socket.
package browser

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
)

// Defaults for the zero Config fields.
const (
	DefaultBinary        = "/opt/chrome/chrome"
	DefaultNode          = "/usr/local/bin/node"
	DefaultServiceScript = "/opt/onyx/browser-service/main.ts"
	DefaultStartTimeout  = 20 * time.Second
	defaultSocketDir     = "/run/onyx-browser"
)

// RelayPort is the guest vsock port that the daemon relays to the service
// socket.
const RelayPort = 3011

// ServiceProtocol is the version of the service protocol that RelayPort
// relays: BrowserStartResponse.service_protocol.
const ServiceProtocol = 1

const socketName = "service.sock"

const (
	stderrTailBytes = 8 << 10
	closeTimeout    = 10 * time.Second
	stopTimeout     = 5 * time.Second
	pollInterval    = 100 * time.Millisecond
)

// Config configures a Browser.
type Config struct {
	// Binary is the Chrome that the service launches.
	Binary        string
	ServiceScript string
	Node          string
	// SocketDir holds the service socket. The daemon makes it (mode 0700,
	// owned by Credential).
	SocketDir string
	// SessionsRoot is the service's ONYX_SESSIONS_ROOT.
	SessionsRoot string
	// Isolator must not be the executions' isolator: a cgroup root of its
	// own keeps the browser out of the execution records and kills.
	Isolator execs.Isolator
	// Credential runs the service and Chrome as this user. Nil: the daemon
	// user.
	Credential *syscall.Credential
	// Env goes over the env that Start gets, for example the HOME, USER and
	// LOGNAME of the Credential user.
	Env []string
	// NoSandbox turns off Chrome's sandbox, for a container that has no
	// user namespaces.
	NoSandbox    bool
	StartTimeout time.Duration
	Log          *slog.Logger
}

// Browser starts and stops the browser service and its Chrome. It is safe
// for concurrent use.
type Browser struct {
	cfg Config
	mu  sync.Mutex
	// launches names each launch's group: a group that failed to close must
	// not block the next launch. Daemon start-up removes leftovers.
	launches int
	run      *running // nil: no browser
}

type running struct {
	pid     int
	done    chan struct{} // closed when the service exits
	stderr  *tail
	group   execs.Group
	profile string
}

func (r *running) exited() bool {
	select {
	case <-r.done:
		return true
	default:
		return false
	}
}

// New returns a Browser with the defaults for zero fields.
func New(cfg Config) *Browser {
	if cfg.Binary == "" {
		cfg.Binary = DefaultBinary
	}
	if cfg.Node == "" {
		cfg.Node = DefaultNode
	}
	if cfg.ServiceScript == "" {
		cfg.ServiceScript = DefaultServiceScript
	}
	if cfg.StartTimeout <= 0 {
		cfg.StartTimeout = DefaultStartTimeout
	}
	if cfg.Log == nil {
		cfg.Log = slog.Default()
	}
	if cfg.SocketDir == "" {
		cfg.SocketDir = defaultSocketDir
	}
	return &Browser{cfg: cfg}
}

// SocketPath is the service socket.
func (b *Browser) SocketPath() string {
	return filepath.Join(b.cfg.SocketDir, socketName)
}

// Credential is the user of the service and Chrome; nil is the daemon user.
func (b *Browser) Credential() *syscall.Credential {
	return b.cfg.Credential
}

// Start makes sure that the service runs Chrome with profileDir and accepts
// connections. A service with another profile dir is stopped first.
// prepare runs before a launch. started is true when this call launched the
// service. env is the environment of the service and Chrome.
func (b *Browser) Start(ctx context.Context, profileDir string, env []string, prepare func() error) (started bool, err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if r := b.run; r != nil && !r.exited() && r.profile == profileDir && b.accepts(ctx) {
		return false, nil
	}
	// A canceled call says nothing about the browser: keep it.
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if r := b.run; r != nil {
		if r.exited() {
			b.cfg.Log.Warn("browser service exited", "pid", r.pid, "stderr", strings.TrimSpace(r.stderr.String()))
		}
		if err := b.stopLocked(); err != nil {
			b.cfg.Log.Warn("stop the old browser", "err", err)
		}
	}
	if prepare != nil {
		if err := prepare(); err != nil {
			return false, fmt.Errorf("prepare the profile: %w", err)
		}
	}
	r, err := b.launch(profileDir, env)
	if err != nil {
		return false, fmt.Errorf("start the browser service: %w", err)
	}
	b.run = r
	if err := b.waitUntil(ctx, r.done, b.accepts); err != nil {
		return false, withStderr(errors.Join(err, b.stopLocked()), r.stderr)
	}
	b.cfg.Log.Info("browser started", "pid", r.pid, "socket", b.SocketPath(), "profile", profileDir)
	return true, nil
}

// Stop ends the service, which closes Chrome cleanly, and kills what is
// left. stopped is false when no browser ran.
func (b *Browser) Stop() (stopped bool, err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run == nil {
		return false, nil
	}
	return true, b.stopLocked()
}

func (b *Browser) stopLocked() error {
	r := b.run
	b.run = nil
	var err error
	// SIGTERM makes the service close Chrome, which then writes its cookies
	// to the profile. A kill loses the cookies that are not written yet.
	if !r.exited() {
		if kerr := syscall.Kill(r.pid, syscall.SIGTERM); kerr != nil && !errors.Is(kerr, syscall.ESRCH) {
			err = kerr
		}
	}
	select {
	case <-r.done:
	case <-time.After(closeTimeout):
		err = errors.Join(err, r.group.Kill())
		select {
		case <-r.done:
		case <-time.After(stopTimeout):
			err = errors.Join(err, fmt.Errorf("browser service pid %d did not exit in %v", r.pid, stopTimeout))
		}
	}
	return errors.Join(err, r.group.Kill(), r.group.Close())
}

func (b *Browser) launch(profile string, env []string) (*running, error) {
	if err := b.prepareSocketDir(); err != nil {
		return nil, err
	}
	args, err := json.Marshal(chromeArgs(env, b.cfg.NoSandbox))
	if err != nil {
		return nil, err
	}
	b.launches++
	g, err := b.cfg.Isolator.NewGroup("browser-" + strconv.Itoa(b.launches))
	if err != nil {
		return nil, fmt.Errorf("kill group: %w", err)
	}
	env = append(append(append([]string{}, env...), b.cfg.Env...),
		"ONYX_BROWSER_BINARY="+b.cfg.Binary,
		"ONYX_BROWSER_PROFILE="+profile,
		"ONYX_BROWSER_ARGS="+string(args),
		"ONYX_BROWSER_SOCKET="+b.SocketPath(),
		"ONYX_SESSIONS_ROOT="+b.cfg.SessionsRoot,
	)
	stderr := &tail{max: stderrTailBytes}
	cmd := &exec.Cmd{
		Path: b.cfg.Node, Args: []string{b.cfg.Node, b.cfg.ServiceScript}, Env: env,
		Dir: "/", Stdout: io.Discard, Stderr: stderr,
	}
	g.Prepare(cmd)
	if b.cfg.Credential != nil {
		if cmd.SysProcAttr == nil {
			cmd.SysProcAttr = &syscall.SysProcAttr{}
		}
		cmd.SysProcAttr.Credential = b.cfg.Credential
	}
	if err := cmd.Start(); err != nil {
		_ = g.Close()
		return nil, err
	}
	g.Started(cmd.Process.Pid)
	r := &running{pid: cmd.Process.Pid, done: make(chan struct{}), stderr: stderr, group: g, profile: profile}
	go func() {
		_ = cmd.Wait()
		close(r.done)
	}()
	return r, nil
}

// waitUntil polls ready until it reports true. It fails when done closes
// first or the start timeout ends.
func (b *Browser) waitUntil(ctx context.Context, done <-chan struct{}, ready func(context.Context) bool) error {
	ctx, cancel := context.WithTimeout(ctx, b.cfg.StartTimeout)
	defer cancel()
	tick := time.NewTicker(pollInterval)
	defer tick.Stop()
	for !ready(ctx) {
		select {
		case <-done:
			return errors.New("the browser service exited before it was ready")
		case <-ctx.Done():
			return fmt.Errorf("the browser service was not ready: %w", ctx.Err())
		case <-tick.C:
		}
	}
	return nil
}

func withStderr(err error, t *tail) error {
	if s := strings.TrimSpace(t.String()); s != "" {
		return fmt.Errorf("%w; browser service stderr: %s", err, s)
	}
	return err
}

// chromeArgs returns the Chrome arguments that the service adds to its own.
func chromeArgs(env []string, noSandbox bool) []string {
	args := []string{
		"--no-first-run",
		"--no-default-browser-check",
		"--disable-dev-shm-usage",
		"--disable-gpu",
		"--window-size=1280,800",
	}
	if noSandbox {
		args = append(args, "--no-sandbox")
	}
	// Chrome ignores *_PROXY; the VM reaches the network only through the egress relay.
	if p := lookupEnv(env, "HTTPS_PROXY"); p != "" {
		args = append(args, "--proxy-server="+p)
	} else if p := lookupEnv(env, "HTTP_PROXY"); p != "" {
		args = append(args, "--proxy-server="+p)
	}
	return args
}

func lookupEnv(env []string, key string) string {
	v := ""
	for _, kv := range env {
		if k, val, ok := strings.Cut(kv, "="); ok && k == key {
			v = val
		}
	}
	return v
}

// tail keeps the last max bytes written to it.
type tail struct {
	mu  sync.Mutex
	buf []byte
	max int
}

func (t *tail) Write(p []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.buf = append(t.buf, p...)
	if over := len(t.buf) - t.max; over > 0 {
		t.buf = append(t.buf[:0], t.buf[over:]...)
	}
	return len(p), nil
}

func (t *tail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.buf)
}
