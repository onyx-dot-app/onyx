// Package browser runs the browser service of a guest VM, which launches the
// one long-lived headless Chrome and drives it over a pipe, so Chrome opens
// no DevTools port. The daemon owns both, outside the per-execution cgroups,
// so they outlive the command that asked for them. Clients reach the service
// over its socket.
package browser

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
)

// Defaults for the zero Config fields, except ServiceScript.
const (
	DefaultBinary       = "/opt/chrome/chrome"
	DefaultNode         = "/usr/local/bin/node"
	DefaultStartTimeout = 20 * time.Second
	defaultSocketDir    = "/run/onyx-browser"
)

// DefaultServiceScript is the browser service in the runtime image.
const DefaultServiceScript = "/opt/onyx/browser-service/main.ts"

// RelayPort is the guest vsock port that the daemon relays to the service
// socket.
const RelayPort = 3011

// ServiceProtocol is the protocol of the browser service in this
// repository's runtime image. Health reports it before a start
// (HealthResponse.browser_service_protocol). BrowserStart reports the one
// that the running service gives (Browser.ServiceProtocol), which an image
// with an older service makes lower. The API server refuses a VM with
// another protocol until it restarts, so a change needs the VMs of the older
// image stopped or drained (guest daemon README, Browser).
const ServiceProtocol = 3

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
	Binary string
	// ServiceScript is the browser service that Node runs.
	ServiceScript string
	// Node runs ServiceScript. Empty: DefaultNode.
	Node string
	// SocketDir holds the service socket. The daemon makes it (mode 0700,
	// owned by Credential).
	SocketDir string
	// SessionsRoot is the service's ONYX_SESSIONS_ROOT.
	SessionsRoot string
	// Isolator must not be the executions' isolator: a cgroup root of its
	// own keeps the browser out of the execution records and kills.
	Isolator execs.Isolator
	// Credential runs the service and Chrome as this user. Nil: the daemon user.
	Credential *syscall.Credential
	// Env goes over the env that Start gets: the HOME, USER and LOGNAME of
	// the Credential user.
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
	// warm is true while the run is a blank-template Chrome that waits for
	// a profile. DialService reads it without mu, which Start holds for long.
	warm atomic.Bool
	// stages serializes NewUploadStage and the sweep, which remove old stages.
	stages sync.Mutex
	// filling is held from UploadRoom until its stage is full.
	filling sync.Mutex
}

// proc is a started browser service.
type proc struct {
	pid    int
	done   chan struct{} // closed when the process exits
	stderr *tail
}

func (p *proc) exited() bool {
	select {
	case <-p.done:
		return true
	default:
		return false
	}
}

type running struct {
	proc
	group   execs.Group
	profile string
	source  string
	// token marks the copy of source that this adoption published.
	token string
}

// WarmArg is the guest kernel argument of a blank-Chrome template.
const WarmArg = "onyx.warm=1"

// adoptionRecord names the session profile that adopted the blank-template
// profile source, and its copy token. The browser user can write the
// directory of source, so the record is beside it, in the daemon's directory.
func adoptionRecord(source string) string {
	return filepath.Dir(source) + ".adopted"
}

// discardMark ends an adoption record whose profile a Clear deletes, so a
// restarted daemon finishes the delete and never saves what is left.
const discardMark = "discard"

// writeRecord replaces the adoption record of source in one step.
func writeRecord(source string, lines ...string) error {
	tmp := adoptionRecord(source) + ".tmp"
	if err := os.WriteFile(tmp, []byte(strings.Join(lines, "\n")), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, adoptionRecord(source))
}

// discarding reports whether the adoption record of source has the
// discard mark.
func discarding(source string) bool {
	raw, err := os.ReadFile(adoptionRecord(source))
	return err == nil && strings.HasSuffix(string(raw), "\n"+discardMark)
}

// copyLock is held by the copy helper of source, also after the daemon that
// started it stopped.
func copyLock(source string) string {
	return filepath.Dir(source) + ".lock"
}

// lockCopy takes the copy lock of source. It fails when a copy helper holds it.
func lockCopy(source string) (*os.File, error) {
	lock, err := os.OpenFile(copyLock(source), os.O_RDWR|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		_ = lock.Close()
		return nil, fmt.Errorf("an earlier copy still runs: %w", err)
	}
	return lock, nil
}

// New returns a Browser with the defaults for zero fields.
func New(cfg Config) *Browser {
	if cfg.Binary == "" {
		cfg.Binary = DefaultBinary
	}
	if cfg.Node == "" {
		cfg.Node = DefaultNode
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

// Credential is the user of the service and Chrome; nil is the daemon user.
func (b *Browser) Credential() *syscall.Credential {
	return b.cfg.Credential
}

// SocketPath is the service socket.
func (b *Browser) SocketPath() string {
	return filepath.Join(b.cfg.SocketDir, socketName)
}

// Prep prepares a profile for a launch.
type Prep struct {
	// Check runs before a running service stops, so a profile that cannot
	// launch keeps the running browser. It must not change the profile.
	Check func() error
	// Run runs after the running service stopped, just before the launch, so
	// it never changes a profile that Chrome uses.
	Run func() error
}

// Warm launches a blank browser before the VM has a session drive.
func (b *Browser) Warm(ctx context.Context, profile string, env []string) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.warm.Store(true)
	_, err := b.startLocked(ctx, profile, env, nil)
	// A run that failed to stop may still listen: keep its dial guard.
	if err != nil && b.run == nil {
		b.warm.Store(false)
	}
	return err
}

// Start makes sure that the service runs Chrome with profileDir and accepts
// connections. A service with another profile dir is stopped first. prep
// (if not nil) prepares the profile for a launch. started is true when this
// call launched the service. env is the environment of the service and
// Chrome.
func (b *Browser) Start(ctx context.Context, profileDir string, env []string, prep *Prep) (started bool, err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.startLocked(ctx, profileDir, env, prep)
}

func (b *Browser) startLocked(ctx context.Context, profileDir string, env []string, prep *Prep) (bool, error) {
	var err error
	r := b.run
	if r != nil && !r.exited() && r.profile == profileDir && b.accepts(ctx) {
		return false, nil
	}
	// A canceled call says nothing about the browser: keep it.
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if prep != nil && prep.Check != nil {
		if err := prep.Check(); err != nil {
			return false, fmt.Errorf("check the profile: %w", err)
		}
	}
	if r != nil && b.warm.Load() && prep != nil && !r.exited() && b.accepts(ctx) {
		if prep.Run != nil {
			if err := prep.Run(); err != nil {
				return false, fmt.Errorf("prepare the profile: %w", err)
			}
			prep = nil
		}
		// A saved profile can arrive between placement and session restore.
		if _, err := os.Lstat(profileDir); errors.Is(err, os.ErrNotExist) {
			token := rand.Text()
			// A restarted daemon reads this to save the profile it cannot track.
			if err := writeRecord(r.profile, profileDir, token); err != nil {
				return false, fmt.Errorf("record the adopted profile: %w", err)
			}
			b.warm.Store(false)
			r.source, r.profile, r.token = r.profile, profileDir, token
			return false, nil
		}
	}
	if r != nil {
		if r.exited() {
			b.cfg.Log.Warn("browser service exited", "pid", r.pid, "stderr", strings.TrimSpace(r.stderr.String()))
		}
		if err := b.stopLocked(); err != nil {
			if b.run != nil {
				return false, err
			}
			b.cfg.Log.Warn("stop the old browser", "err", err)
		}
	}
	if prep != nil && prep.Run != nil {
		if err := prep.Run(); err != nil {
			return false, fmt.Errorf("prepare the profile: %w", err)
		}
	}
	// The preparation can take long. A caller that went away gets no launch.
	if err := ctx.Err(); err != nil {
		return false, err
	}
	if r, err = b.launch(profileDir, env); err != nil {
		return false, err
	}
	b.run = r
	if err := b.waitUntil(ctx, r.done, "the browser service", b.accepts); err != nil {
		return false, withStderr(errors.Join(err, b.stopLocked()), "browser service", r.stderr)
	}
	b.cfg.Log.Info("browser started", "pid", r.pid, "profile", profileDir)
	return true, nil
}

// Stop ends the service, which closes Chrome cleanly, and every process in
// its group. stopped is false when no browser ran.
func (b *Browser) Stop() (stopped bool, err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run == nil {
		return false, nil
	}
	return true, b.stopLocked()
}

// Discard is Stop for a clear of the browser data: a profile adopted from the
// blank template is deleted, not copied into the session, so a clear never
// needs space for a second profile.
func (b *Browser) Discard() (stopped bool, err error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	r := b.run
	if r == nil {
		return false, nil
	}
	if r.source == "" {
		return true, b.stopLocked()
	}
	if r.group != nil {
		killErr := r.group.Kill()
		if errors.Is(killErr, os.ErrNotExist) {
			killErr = nil
		}
		// Delete the profile only after its writer is gone.
		if err := errors.Join(killErr, r.group.Close()); err != nil {
			return true, err
		}
		r.group = nil
	}
	if err := discardProfile(r.source, r.profile, r.token); err != nil {
		return true, err
	}
	b.run = nil
	return true, nil
}

// discardProfile deletes an adopted profile source and its copy stage. The
// record says so first: a restarted daemon finishes the delete.
func discardProfile(source, dest, token string) error {
	// A copy helper that outlived its daemon can still publish the profile.
	lock, err := lockCopy(source)
	if err != nil {
		return fmt.Errorf("discard the browser profile: %w", err)
	}
	defer func() { _ = lock.Close() }()
	if err := writeRecord(source, dest, token, discardMark); err != nil {
		return fmt.Errorf("discard the browser profile: %w", err)
	}
	if err := errors.Join(
		os.RemoveAll(dest+".tmp."+token),
		os.RemoveAll(source),
	); err != nil {
		return fmt.Errorf("discard the browser profile: %w", err)
	}
	if err := os.Remove(adoptionRecord(source)); err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("discard the browser profile: %w", err)
	}
	return nil
}

func (b *Browser) stopLocked() error {
	r := b.run
	if r.group == nil {
		b.warm.Store(false)
		return b.saveProfileLocked(r)
	}
	b.run = nil
	var err error
	// SIGTERM makes the service close Chrome, which writes its cookies to the
	// profile. A kill loses the cookies that it has not written yet. An exited
	// service's PID may belong to another process now.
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
	killErr := r.group.Kill()
	closeErr := r.group.Close()
	// A kill of a group that is already gone is no sign of a live process.
	if errors.Is(killErr, os.ErrNotExist) {
		killErr = nil
	}
	err = errors.Join(err, killErr, closeErr)
	// While its processes may live, a warm service must refuse dials and an
	// adopted profile must not be published: keep the run to retry later.
	if (closeErr != nil || killErr != nil) && (r.source != "" || b.warm.Load()) {
		b.run = r
		return err
	}
	b.warm.Store(false)
	if r.source == "" {
		return err
	}
	r.group = nil
	return errors.Join(err, b.saveProfileLocked(r))
}

// The template's /run and the restored scratch disk are different
// filesystems. Publish only a complete copy, as the browser user.
// Keep the source for a later Stop if the disk was full.
func (b *Browser) saveProfileLocked(r *running) error {
	save := b.copyProfile
	// A discard that stopped before its end must never save what is left.
	if discarding(r.source) {
		save = discardProfile
	}
	if err := save(r.source, r.profile, r.token); err != nil {
		b.run = r
		return err
	}
	b.run = nil
	return nil
}

// RecoverAdopted saves the blank-template profile source that an earlier
// daemon process adopted and did not save, or finishes its discard. A failed
// save or discard stays pending: the next Start or Stop retries it and fails
// until it succeeds.
func (b *Browser) RecoverAdopted(source string) error {
	raw, err := os.ReadFile(adoptionRecord(source))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	lines := strings.Split(string(raw), "\n")
	if len(lines) < 2 || len(lines) > 3 || lines[0] == "" || lines[1] == "" ||
		(len(lines) == 3 && lines[2] != discardMark) {
		return errors.New("bad adoption record")
	}
	dest, token := lines[0], lines[1]
	b.mu.Lock()
	defer b.mu.Unlock()
	// A copy deletes the source only after it published the profile, so a
	// missing source is a finished copy or a discard that stopped before
	// it removed the record.
	if _, err := os.Lstat(source); errors.Is(err, os.ErrNotExist) {
		if err := os.Remove(adoptionRecord(source)); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		return nil
	}
	return b.saveProfileLocked(&running{source: source, profile: dest, token: token})
}

func (b *Browser) copyProfile(source, dest, token string) error {
	ctx, cancel := context.WithTimeout(context.Background(), closeTimeout)
	defer cancel()
	// The token makes a retry after a published copy succeed, and never
	// accepts an unrelated profile at dest.
	// The source must be gone before the adoption ends: a clear deletes only
	// the session copy.
	stage := dest + ".tmp." + token
	// The helper keeps the lock until it exits, so a helper that outlived its
	// daemon never shares the stage with a recovery copy.
	lock, err := lockCopy(source)
	if err != nil {
		return fmt.Errorf("save browser profile: %w", err)
	}
	defer func() { _ = lock.Close() }()
	cmd := exec.CommandContext(ctx, "/bin/sh", "-ec", `
 if [ "$(cat "$2/.onyx-adoption" 2>/dev/null)" = "$3" ]; then rm -rf "$1"; exit 0; fi
 rm -rf "$4"
 mkdir -m 0700 "$4"
 cp -a "$1/." "$4/"
 printf %s "$3" >"$4/.onyx-adoption"
 mv -Tn "$4" "$2"
 test ! -d "$4"
 rm -rf "$1"`, "save-browser", source, dest, token, stage)
	cmd.Env = []string{"PATH=/usr/bin:/bin"}
	cmd.ExtraFiles = []*os.File{lock}
	// A timeout kills the whole copy, not only the shell.
	cmd.SysProcAttr = &syscall.SysProcAttr{Credential: b.cfg.Credential, Setpgid: true}
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	if err := cmd.Run(); err != nil {
		_ = os.RemoveAll(stage)
		return fmt.Errorf("save browser profile: %w", err)
	}
	if err := os.Remove(adoptionRecord(source)); err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	return nil
}

func (b *Browser) launch(profile string, env []string) (*running, error) {
	if err := b.prepareSocketDir(); err != nil {
		return nil, err
	}
	args, _ := json.Marshal(chromeArgs(env, b.cfg.NoSandbox))
	b.launches++
	g, err := b.cfg.Isolator.NewGroup("chrome-" + strconv.Itoa(b.launches))
	if err != nil {
		return nil, fmt.Errorf("kill group: %w", err)
	}
	env = append(append(slices.Clone(env), b.cfg.Env...),
		"ONYX_BROWSER_BINARY="+b.cfg.Binary,
		"ONYX_BROWSER_PROFILE="+profile,
		"ONYX_BROWSER_ARGS="+string(args),
		"ONYX_BROWSER_SOCKET="+b.SocketPath(),
		"ONYX_SESSIONS_ROOT="+b.cfg.SessionsRoot,
		"ONYX_BROWSER_UPLOADS="+b.UploadsDir(),
	)
	cmd := &exec.Cmd{Path: b.cfg.Node, Args: []string{b.cfg.Node, b.cfg.ServiceScript}, Env: env}
	p, err := b.startProc(g, cmd)
	if err != nil {
		_ = g.Close()
		return nil, fmt.Errorf("start the browser service: %w", err)
	}
	g.Started(p.pid)
	return &running{proc: *p, group: g, profile: profile}, nil
}

// startProc starts cmd in group g, as the browser user, in "/" with stdout
// discarded and the stderr tail kept.
func (b *Browser) startProc(g execs.Group, cmd *exec.Cmd) (*proc, error) {
	stderr := &tail{max: stderrTailBytes}
	cmd.Dir, cmd.Stdout, cmd.Stderr = "/", io.Discard, stderr
	b.prepare(g, cmd)
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	p := &proc{pid: cmd.Process.Pid, done: make(chan struct{}), stderr: stderr}
	go func() {
		_ = cmd.Wait()
		close(p.done)
	}()
	return p, nil
}

func (b *Browser) prepare(g execs.Group, cmd *exec.Cmd) {
	g.Prepare(cmd)
	if b.cfg.Credential != nil {
		if cmd.SysProcAttr == nil {
			cmd.SysProcAttr = &syscall.SysProcAttr{}
		}
		cmd.SysProcAttr.Credential = b.cfg.Credential
	}
}

// waitUntil polls ready until it reports true. It fails when done closes
// first or the start timeout ends. what names the process that done tracks.
func (b *Browser) waitUntil(ctx context.Context, done <-chan struct{}, what string, ready func(context.Context) bool) error {
	ctx, cancel := context.WithTimeout(ctx, b.cfg.StartTimeout)
	defer cancel()
	tick := time.NewTicker(pollInterval)
	defer tick.Stop()
	for !ready(ctx) {
		select {
		case <-done:
			return fmt.Errorf("%s exited before it was ready", what)
		case <-ctx.Done():
			return fmt.Errorf("%s was not ready: %w", what, ctx.Err())
		case <-tick.C:
		}
	}
	return nil
}

func withStderr(err error, name string, t *tail) error {
	if s := strings.TrimSpace(t.String()); s != "" {
		return fmt.Errorf("%w; %s stderr: %s", err, name, s)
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
