// Package browsertest turns a test binary into a fake browser service for
// tests of the browser package and its callers. It also has the service
// framing for tests.
package browsertest

import (
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"testing"
)

// ServiceScript is the browser.Config.ServiceScript that makes the test
// binary (as browser.Config.Node) a fake browser service.
const ServiceScript = "fake-browser-service"

// EnvServiceMode selects the fake service: empty serves, ServiceFail fails.
const EnvServiceMode = "GUESTD_FAKE_SERVICE"

// ServiceFail writes "service boom" to stderr and exits with status 1.
const ServiceFail = "fail"

// LaunchedFile is the file that the fake writes in ONYX_BROWSER_PROFILE
// when it starts, like Chrome making its profile.
const LaunchedFile = "launched"

// FlushedFile is the file that the fake writes in ONYX_BROWSER_PROFILE on
// SIGTERM before it exits 0, like Chrome flushing its profile.
const FlushedFile = "flushed"

// Status is the result of every call to the fake service.
type Status struct {
	Method       string   `json:"method"`
	Profile      string   `json:"profile"`
	Binary       string   `json:"binary"`
	Args         []string `json:"args"`
	SessionsRoot string   `json:"sessionsRoot"`
	Home         string   `json:"home"`
	PID          int      `json:"pid"`
	UID          int      `json:"uid"`
}

// Main makes the process a fake service when its first argument is
// ServiceScript; it then never returns. Call it first in TestMain.
func Main() {
	if len(os.Args) > 1 && os.Args[1] == ServiceScript {
		serviceMain()
	}
}

// Binary returns the path of the running test binary.
func Binary(t testing.TB) string {
	t.Helper()
	p, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func fail(err error) {
	fmt.Fprintln(os.Stderr, "fake service:", err)
	os.Exit(1)
}

func serviceMain() {
	if os.Getenv(EnvServiceMode) == ServiceFail {
		fmt.Fprintln(os.Stderr, "service boom")
		os.Exit(1)
	}
	st := Status{
		Profile: os.Getenv("ONYX_BROWSER_PROFILE"), Binary: os.Getenv("ONYX_BROWSER_BINARY"),
		SessionsRoot: os.Getenv("ONYX_SESSIONS_ROOT"), Home: os.Getenv("HOME"), PID: os.Getpid(), UID: os.Getuid(),
	}
	if err := json.Unmarshal([]byte(os.Getenv("ONYX_BROWSER_ARGS")), &st.Args); err != nil {
		fail(err)
	}
	if err := os.MkdirAll(st.Profile, 0o700); err != nil {
		fail(err)
	}
	if err := os.WriteFile(filepath.Join(st.Profile, LaunchedFile), nil, 0o600); err != nil {
		fail(err)
	}
	term := make(chan os.Signal, 1)
	signal.Notify(term, syscall.SIGTERM)
	go func() {
		<-term
		_ = os.WriteFile(filepath.Join(st.Profile, FlushedFile), nil, 0o600)
		os.Exit(0)
	}()
	ln, err := net.Listen("unix", os.Getenv("ONYX_BROWSER_SOCKET"))
	if err != nil {
		fail(err)
	}
	for {
		conn, err := ln.Accept()
		if err != nil {
			os.Exit(1)
		}
		go func() {
			defer func() { _ = conn.Close() }()
			var call struct {
				Method string `json:"method"`
			}
			if err := ReadJSON(conn, &call); err != nil {
				return
			}
			res := st
			res.Method = call.Method
			_ = WriteJSON(conn, map[string]any{"ok": true, "result": res})
		}()
	}
}

const kindJSON = 1

const maxFrame = 16 << 20

// WriteJSON writes v as one JSON frame: a 4-byte big-endian length of the
// rest, the kind byte, then the payload.
func WriteJSON(w io.Writer, v any) error {
	payload, err := json.Marshal(v)
	if err != nil {
		return err
	}
	buf := make([]byte, 5+len(payload))
	binary.BigEndian.PutUint32(buf, uint32(1+len(payload)))
	buf[4] = kindJSON
	copy(buf[5:], payload)
	_, err = w.Write(buf)
	return err
}

// ReadJSON reads one frame, which must be JSON, into v.
func ReadJSON(r io.Reader, v any) error {
	var head [5]byte
	if _, err := io.ReadFull(r, head[:]); err != nil {
		return err
	}
	n := binary.BigEndian.Uint32(head[:4])
	if n == 0 || n > maxFrame {
		return fmt.Errorf("bad frame length %d", n)
	}
	payload := make([]byte, n-1)
	if _, err := io.ReadFull(r, payload); err != nil {
		return err
	}
	if head[4] != kindJSON {
		return errors.New("not a JSON frame")
	}
	return json.Unmarshal(payload, v)
}
