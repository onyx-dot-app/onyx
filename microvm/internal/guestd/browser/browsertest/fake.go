// Package browsertest turns a test binary into a fake browser service for
// tests of the browser package and its callers. It also has the service
// framing for tests.
package browsertest

import (
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"syscall"
	"testing"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browserframe"
)

// EnvMode selects the fake service: ModeServe or ModeFail.
const EnvMode = "GUESTD_FAKE_SERVICE"

// EnvProtocol is the protocol that ModeServe gives to a protocol hello
// (default Protocol). ProtocolNone closes the connection with no answer, as
// a service from before the protocol hello does.
const EnvProtocol = "GUESTD_FAKE_PROTOCOL"

// Protocol is the default answer to a protocol hello.
const Protocol = 3

// ProtocolNone is the EnvProtocol of a service without the protocol hello.
const ProtocolNone = "none"

const (
	// ModeServe writes LaunchedFile in ONYX_BROWSER_PROFILE and answers
	// every call on ONYX_BROWSER_SOCKET with its settings. On SIGTERM it
	// writes FlushedFile there and exits 0, like Chrome flushing its profile.
	ModeServe = "serve"
	// ModeFail writes "boom" to stderr and exits with status 1.
	ModeFail = "fail"
)

// LaunchedFile is the file that ModeServe writes in the profile at start.
const LaunchedFile = "launched"

// FlushedFile is the file that ModeServe writes in the profile on a clean exit.
const FlushedFile = "flushed"

// ServiceScript is the browser.Config.ServiceScript that makes the test
// binary (as browser.Config.Node) a fake browser service.
const ServiceScript = "fake-browser-service"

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

func serviceMain() {
	if os.Getenv(EnvMode) == ModeFail {
		fmt.Fprintln(os.Stderr, "boom")
		os.Exit(1)
	}
	profile := os.Getenv("ONYX_BROWSER_PROFILE")
	var args []string
	err := json.Unmarshal([]byte(os.Getenv("ONYX_BROWSER_ARGS")), &args)
	if err == nil {
		err = os.MkdirAll(profile, 0o700)
	}
	if err == nil {
		err = os.WriteFile(filepath.Join(profile, LaunchedFile), nil, 0o600)
	}
	term := make(chan os.Signal, 1)
	signal.Notify(term, syscall.SIGTERM)
	go func() {
		<-term
		_ = os.WriteFile(filepath.Join(profile, FlushedFile), nil, 0o600)
		os.Exit(0)
	}()
	var ln net.Listener
	if err == nil {
		ln, err = net.Listen("unix", os.Getenv("ONYX_BROWSER_SOCKET"))
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "fake service:", err)
		os.Exit(1)
	}
	for {
		conn, err := ln.Accept()
		if err != nil {
			os.Exit(1)
		}
		go func() {
			defer func() { _ = conn.Close() }()
			var call struct {
				Op     string `json:"op"`
				Method string `json:"method"`
			}
			if err := ReadJSON(conn, &call); err != nil {
				return
			}
			if call.Op == "protocol" {
				answerProtocol(conn)
				return
			}
			_ = WriteJSON(conn, map[string]any{"ok": true, "result": map[string]any{
				"method": call.Method, "profile": profile, "binary": os.Getenv("ONYX_BROWSER_BINARY"), "args": args,
				"sessionsRoot": os.Getenv("ONYX_SESSIONS_ROOT"), "home": os.Getenv("HOME"), "pid": os.Getpid(),
			}})
		}()
	}
}

// WriteJSON writes v as one JSON frame.
func WriteJSON(w io.Writer, v any) error { return browserframe.WriteJSON(w, v) }

// ReadJSON reads one frame, which must be JSON, into v.
func ReadJSON(r io.Reader, v any) error { return browserframe.ReadJSON(r, v) }

func answerProtocol(conn net.Conn) {
	v := os.Getenv(EnvProtocol)
	if v == ProtocolNone {
		return
	}
	p := Protocol
	if v != "" {
		p, _ = strconv.Atoi(v)
	}
	_ = WriteJSON(conn, map[string]any{"protocol": p})
}
