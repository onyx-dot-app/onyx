//go:build kvm && linux

package kvmtest

import (
	"context"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browsertest"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

// devToolsProbe prints how many TCP listeners in the VM answer a DevTools
// /json/version request, and how many listeners the browser user has.
const devToolsProbe = `python3 - <<'PY'
import json, urllib.request
ports, browser = set(), 0
for name in ("/proc/net/tcp", "/proc/net/tcp6"):
    for line in open(name).readlines()[1:]:
        f = line.split()
        if f[3] == "0A":
            ports.add(int(f[1].rsplit(":", 1)[1], 16))
            browser += f[7] == "900"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
answers = 0
for port in sorted(ports):
    try:
        body = opener.open("http://127.0.0.1:%d/json/version" % port, timeout=3).read()
        answers += "webSocketDebuggerUrl" in json.loads(body)
    except Exception:
        pass
print("devtools=%d browser-listeners=%d" % (answers, browser))
PY`

// rendererSandbox prints one line per renderer that runs without Chrome's
// sandbox (no seccomp filter, or --no-sandbox), then whether any renderer
// runs.
const rendererSandbox = `n=0
for p in $(pgrep -u 900 -f -- '--type=renderer'); do
  n=$((n + 1))
  grep -q '^Seccomp:[[:space:]]*2$' /proc/$p/status || echo "no seccomp filter: $p"
  tr '\0' '\n' </proc/$p/cmdline | grep -qx -- --no-sandbox && echo "no sandbox: $p"
done
[ "$n" -gt 0 ] && echo renderers-sandboxed`

// TestIsolationKVM checks the walls between the chats of one VM and the
// browser, on a craft-runtime root drive with the production daemon
// defaults (commands as session users, the browser as onyx-browser):
//
//   - a command in session A reaches no Chrome DevTools endpoint, and cannot
//     read the profile session or the service socket dir;
//   - Chrome's renderers run in its sandbox;
//   - a command in session A cannot list the sessions root, or read or write
//     session B, B's tool results or B's home;
//   - the browser works: a service call opens a page, and a download lands
//     in the chat's downloads/, readable by that chat only.
//
// Build the root drive with deployment/craft-runtime/check-kvm.sh, which
// runs this test, or see deployment/craft-runtime/README.md.
func TestIsolationKVM(t *testing.T) {
	if os.Getenv("KVM_ISOLATION") != "1" {
		t.Skip("set KVM_ISOLATION=1 with a craft-runtime rootfs that has the production daemon command")
	}
	e := loadEnv(t)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	defer cancel()
	v := bootVM(t, e, "isolation", "")
	if _, err := waitHealth(ctx, v); err != nil {
		t.Fatalf("health: %v\n%s", err, v.console())
	}
	c, _ := client(t, v)
	key := randHex(32)
	if _, err := keyInit(ctx, c, key, initRequest("isolation")); err != nil {
		t.Fatal(err)
	}
	kctx := keyed(ctx, key)
	const (
		profile = "0b7c6f9e-4a1d-4d2b-9a57-3f1e2c8d9a10"
		a       = "5f0e3c1a-8b2d-4e6f-9a1b-2c3d4e5f6a7b"
		b       = "7c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
	)
	in := func(session, script string) string {
		t.Helper()
		r, err := run(kctx, c, &pb.Command{Argv: []string{"bash", "-c", script}, SessionId: session})
		if err != nil {
			t.Fatalf("%s in %s: %v", script, session, err)
		}
		t.Logf("%s in %s:\n%s%s", strings.SplitN(script, "\n", 2)[0], session, r.stdout, r.stderr)
		return r.stdout
	}
	expect := func(what, got, want string) {
		t.Helper()
		if got != want {
			t.Errorf("%s: got %q, want %q", what, got, want)
		}
	}

	if resp, err := c.BrowserStart(kctx, &pb.BrowserStartRequest{ProfileSessionId: profile}); err != nil || resp.GetServiceProtocol() != browser.ServiceProtocol {
		t.Fatalf("browser start: %v %v", resp, err)
	}
	if _, err := c.BrowserStart(kctx, &pb.BrowserStartRequest{ProfileSessionId: profile}); err != nil {
		t.Fatalf("repeat browser start: %v", err)
	}
	serviceCall(ctx, t, v, b, "open", map[string]any{"url": "about:blank"})

	// Session users, homes and the sessions root.
	idA := in(a, `echo "$(id -u) $(id -un) $HOME"; stat -c '%U:%G %a' . downloads "$HOME"`)
	idB := in(b, `echo secret-b > secret.txt; id -u`)
	uidA, _, _ := strings.Cut(idA, " ")
	uidB := strings.TrimSpace(idB)
	if uidA == uidB || !strings.HasPrefix(uidA, "200") || !strings.HasPrefix(uidB, "200") {
		t.Fatalf("session users: A %q, B %q", idA, idB)
	}
	expect("session A user", idA, uidA+" onyx-"+uidA+" /home/onyx/homes/"+uidA+"\n"+
		"onyx-"+uidA+":onyx-browser 750\nonyx-"+uidA+":onyx-browser 2770\nonyx-"+uidA+":onyx-"+uidA+" 700\n")

	// B's tool results, written by the daemon as for a tool result spill.
	ws, err := c.WriteFile(kctx)
	if err != nil {
		t.Fatal(err)
	}
	data := []byte("result-b")
	if err := ws.Send(&pb.WriteFileRequest{Part: &pb.WriteFileRequest_Header{Header: &pb.WriteFileHeader{
		Path: "/tmp/onyx/tool-results/" + b + "/m1_call.txt", Size: int64(len(data)), MakeParents: true}}}); err != nil {
		t.Fatal(err)
	}
	if err := ws.Send(&pb.WriteFileRequest{Part: &pb.WriteFileRequest_Data{Data: data}}); err != nil {
		t.Fatal(err)
	}
	if _, err := ws.CloseAndRecv(); err != nil {
		t.Fatalf("write B's tool result: %v", err)
	}
	expect("B reads its own files", in(b, `cat secret.txt /tmp/onyx/tool-results/`+b+`/m1_call.txt`), "secret-b\nresult-b")

	denied := func(script string) string { return "(" + script + ") >/dev/null 2>&1 && echo open || echo closed" }
	expect("A against B", in(a, strings.Join([]string{
		denied("ls /home/onyx/workspaces"),
		denied("ls /home/onyx/workspaces/" + b),
		denied("cat /home/onyx/workspaces/" + b + "/secret.txt"),
		denied("echo x > /home/onyx/workspaces/" + b + "/planted"),
		denied("ls /tmp/onyx/tool-results"),
		denied("cat /tmp/onyx/tool-results/" + b + "/m1_call.txt"),
		denied("echo x > /tmp/onyx/tool-results/" + b + "/planted"),
		denied("ls /home/onyx/homes/" + uidB),
		denied("ls /home/onyx/workspaces/" + b + "/downloads"),
	}, "\n")), strings.Repeat("closed\n", 9))

	// The browser profile, the service socket and Chrome's DevTools.
	expect("A against the browser", in(a, strings.Join([]string{
		denied("ls /home/onyx/workspaces/" + profile),
		denied("cat /home/onyx/workspaces/" + profile + "/chrome/Default/Cookies"),
		denied("ls /run/onyx-browser"),
		denied("ls /home/onyx-browser"),
		devToolsProbe,
	}, "\n")), "closed\nclosed\nclosed\nclosed\ndevtools=0 browser-listeners=0\n")
	expect("renderer sandbox", in(a, rendererSandbox), "renderers-sandboxed\n")
	if _, err := run(kctx, c, &pb.Command{Argv: []string{"true"}, SessionId: profile}); err == nil {
		t.Error("a command ran in the browser profile session")
	}

	// The browser works for chat A: a page from a server that A runs, then a
	// download into A's downloads/.
	st, err := c.Start(kctx, &pb.StartRequest{Command: &pb.Command{SessionId: a, Argv: []string{"bash", "-c",
		`mkdir -p site && cd site && printf report-a > report.bin && exec python3 -m http.server 8765 --bind 127.0.0.1`}}})
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _, _ = c.Cancel(kctx, &pb.CancelRequest{ExecutionId: st.GetStarted().GetExecutionId()}) }()
	in(a, `for i in $(seq 50); do curl -sf --noproxy '*' -o /dev/null http://127.0.0.1:8765/ && break; sleep 0.2; done`)
	opened := serviceCall(ctx, t, v, a, "open", map[string]any{"url": "http://127.0.0.1:8765/"})
	if tab, _ := opened["tab"].(map[string]any); !strings.Contains(tab["title"].(string), "Directory listing") {
		t.Fatalf("open a page: %v", opened)
	}
	downloadCall(ctx, t, v, a, "http://127.0.0.1:8765/report.bin")
	expect("the download is A's", in(a, `for i in $(seq 100); do [ -s downloads/report.bin ] && break; sleep 0.1; done
cat downloads/report.bin; echo; stat -c '%U %a' downloads/report.bin`), "report-a\nonyx-browser 644\n")

	// A chat that only uses the browser has no folder until BrowserStart names it.
	const c3 = "9e8d7c6b-5a4f-4e3d-8c2b-1a0f9e8d7c6b"
	if _, err := c.BrowserStart(kctx, &pb.BrowserStartRequest{ProfileSessionId: profile, ChatSessionId: c3}); err != nil {
		t.Fatalf("browser start for a new chat: %v", err)
	}
	serviceCall(ctx, t, v, c3, "open", map[string]any{"url": "about:blank"})
	downloadCall(ctx, t, v, c3, "http://127.0.0.1:8765/report.bin")
	expect("the download is the browser-only chat's", in(c3, `for i in $(seq 100); do [ -s downloads/report.bin ] && break; sleep 0.1; done
cat downloads/report.bin`), "report-a")
}

// downloadCall opens a URL that starts a download. The service answers it
// with an error that names the downloads folder.
func downloadCall(ctx context.Context, t *testing.T, v *vm, chat, url string) {
	t.Helper()
	conn, err := dialVsock(ctx, v.vsock(), browser.RelayPort)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(60 * time.Second))
	if err := browsertest.WriteJSON(conn, map[string]any{"op": "call", "chat": chat, "method": "navigate", "params": map[string]any{"url": url}}); err != nil {
		t.Fatal(err)
	}
	var res struct {
		OK    bool `json:"ok"`
		Error struct {
			Message string `json:"message"`
		} `json:"error"`
	}
	if err := browsertest.ReadJSON(conn, &res); err != nil || res.OK || !strings.Contains(res.Error.Message, "downloads/") {
		t.Fatalf("download: %+v %v", res, err)
	}
}
