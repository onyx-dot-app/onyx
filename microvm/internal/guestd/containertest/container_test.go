//go:build container

package containertest

import (
	"archive/tar"
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials"
	"google.golang.org/grpc/metadata"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

func env(t *testing.T, name string) string {
	t.Helper()
	v := os.Getenv(name)
	if v == "" {
		t.Fatalf("%s is not set", name)
	}
	return v
}

func dial(t *testing.T) (pb.SandboxdClient, string) {
	t.Helper()
	caPEM, err := os.ReadFile(env(t, "SANDBOXD_CA"))
	if err != nil {
		t.Fatal(err)
	}
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caPEM) {
		t.Fatal("SANDBOXD_CA has no certificate")
	}
	rawKey, err := os.ReadFile(env(t, "SANDBOXD_KEY"))
	if err != nil {
		t.Fatal(err)
	}
	creds := credentials.NewTLS(&tls.Config{RootCAs: pool, ServerName: "localhost", MinVersion: tls.VersionTLS13})
	conn, err := grpc.NewClient("passthrough:///"+env(t, "SANDBOXD_ADDR"), grpc.WithTransportCredentials(creds))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return pb.NewSandboxdClient(conn), strings.TrimSpace(string(rawKey))
}

func run(ctx context.Context, t *testing.T, c pb.SandboxdClient, cmd *pb.Command) (string, *pb.ExecResult) {
	t.Helper()
	s, err := c.Run(ctx, &pb.RunRequest{Command: cmd})
	if err != nil {
		t.Fatal(err)
	}
	var out strings.Builder
	var res *pb.ExecResult
	for {
		ev, err := s.Recv()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			t.Fatalf("run %v: %v", cmd.GetArgv(), err)
		}
		switch x := ev.GetEvent().(type) {
		case *pb.ExecEvent_Output:
			out.Write(x.Output.GetData())
		case *pb.ExecEvent_Result:
			res = x.Result
		}
	}
	if res == nil {
		t.Fatalf("run %v: no result", cmd.GetArgv())
	}
	return out.String(), res
}

func writeFile(ctx context.Context, t *testing.T, c pb.SandboxdClient, session, path string, data []byte) {
	t.Helper()
	ws, err := c.WriteFile(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := ws.Send(&pb.WriteFileRequest{Part: &pb.WriteFileRequest_Header{Header: &pb.WriteFileHeader{
		SessionId: session, Path: path, Size: int64(len(data)), MakeParents: true,
	}}}); err != nil {
		t.Fatal(err)
	}
	if err := ws.Send(&pb.WriteFileRequest{Part: &pb.WriteFileRequest_Data{Data: data}}); err != nil {
		t.Fatal(err)
	}
	if _, err := ws.CloseAndRecv(); err != nil {
		t.Fatalf("WriteFile %s: %v", path, err)
	}
}

func bash(session, script string) *pb.Command {
	return &pb.Command{Argv: []string{"bash", "-c", script}, SessionId: session}
}

func TestContainerDaemon(t *testing.T) {
	c, key := dial(t)
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()

	h, err := c.Health(ctx, &pb.HealthRequest{}, grpc.WaitForReady(true))
	if err != nil {
		t.Fatal(err)
	}
	if !h.GetKeySet() || h.GetInitialized() {
		t.Fatalf("health before Init: %v", h)
	}
	if _, err := c.SetKey(ctx, &pb.SetKeyRequest{Key: strings.Repeat("x", 32)}); err == nil {
		t.Fatal("SetKey replaced the key file key")
	}
	kctx := metadata.AppendToOutgoingContext(ctx, guestd.KeyHeader, key)
	ir, err := c.Init(kctx, &pb.InitRequest{
		HostTime: timestamppb.Now(), Entropy: make([]byte, 32), Generation: 1, SandboxId: "check",
		SessionIds: []string{"s1"}, Env: map[string]string{"FROM_INIT": "yes"},
	})
	if err != nil {
		t.Fatalf("Init: %v", err)
	}
	if ir.GetClockStep().AsDuration() != 0 || ir.GetEntropyCredited() || ir.GetAttached() {
		t.Fatalf("Init did VM steps: %v", ir)
	}

	checkIsolation(kctx, t, c)

	out, res := run(kctx, t, c, bash("s1", `echo "$(id -u):$(id -g) $(pwd) $FROM_INIT"`))
	if res.GetExitCode() != 0 || strings.TrimSpace(out) != "20002:20002 /home/onyx/workspaces/s1 yes" {
		t.Fatalf("command: %q %v", out, res)
	}

	data := []byte("hello from the container check\n")
	writeFile(kctx, t, c, "s1", "out/a.txt", data)
	out, res = run(kctx, t, c, bash("s1", `stat -c %u out/a.txt; cat out/a.txt`))
	if res.GetExitCode() != 0 || out != "20002\n"+string(data) {
		t.Fatalf("written file: %q %v", out, res)
	}

	installSkill(kctx, t, c)
	out, res = run(kctx, t, c, bash("", `cat /var/lib/onyx/skills/check/SKILL.md`))
	if res.GetExitCode() != 0 || out != "# check\n" {
		t.Fatalf("skill: %q %v", out, res)
	}

	out, res = run(kctx, t, c, bash("", `for p in /workspace /usr/local/bin /usr/local/bin/firewall-init /usr/local/bin/guest-daemon; do [ -w "$p" ] && echo "writable $p"; done; cat /proc/1/comm`))
	if res.GetExitCode() != 0 || out != "tini\n" {
		t.Fatalf("root-owned paths and PID 1: %q %v", out, res)
	}

	for range 5 {
		if _, res := run(kctx, t, c, bash("", `sleep 60 & exit 0`)); res.GetExitCode() != 0 {
			t.Fatalf("background command: %v", res)
		}
	}
	out, res = run(kctx, t, c, bash("", `for i in $(seq 50); do z=$(ps -eo stat= | grep -c '^Z'); [ "$z" = 0 ] && break; sleep 0.1; done; echo "$z"`))
	if strings.TrimSpace(out) != "0" {
		t.Fatalf("zombies after background commands: %q %v", out, res)
	}

	// SANDBOXD_EGRESS_URL is a server that the check starts next to the
	// sandbox: it answers without the lockdown, and the lockdown rejects it.
	url := env(t, "SANDBOXD_EGRESS_URL")
	out, _ = run(kctx, t, c, &pb.Command{Argv: []string{"bash", "-c", `curl -sS -o /dev/null --noproxy '*' --max-time 10 "$1" 2>&1; echo "exit=$?"`, "_", url}})
	want := "exit=0"
	if os.Getenv("SANDBOXD_LOCKDOWN") == "1" {
		// 7: connection refused (the REJECT rule), not a timeout or DNS error.
		want = "exit=7"
	}
	if !strings.HasSuffix(strings.TrimSpace(out), want) {
		t.Fatalf("egress to %s: %q, want %s", url, out, want)
	}
}

func installSkill(ctx context.Context, t *testing.T, c pb.SandboxdClient) {
	t.Helper()
	var buf bytes.Buffer
	tw := tar.NewWriter(&buf)
	body := []byte("# check\n")
	for _, h := range []*tar.Header{
		{Name: "check/", Typeflag: tar.TypeDir, Mode: 0o755},
		{Name: "check/SKILL.md", Typeflag: tar.TypeReg, Mode: 0o644, Size: int64(len(body))},
	} {
		if err := tw.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		if h.Typeflag == tar.TypeReg {
			if _, err := tw.Write(body); err != nil {
				t.Fatal(err)
			}
		}
	}
	if err := tw.Close(); err != nil {
		t.Fatal(err)
	}
	sum := sha256.Sum256(buf.Bytes())
	s, err := c.InstallSkill(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err := s.Send(&pb.InstallSkillRequest{Part: &pb.InstallSkillRequest_Header{Header: &pb.InstallSkillHeader{
		Name: "check", Version: "1", SizeBytes: int64(buf.Len()), Sha256: hex.EncodeToString(sum[:]),
	}}}); err != nil {
		t.Fatal(err)
	}
	if err := s.Send(&pb.InstallSkillRequest{Part: &pb.InstallSkillRequest_Data{Data: buf.Bytes()}}); err != nil {
		t.Fatal(err)
	}
	if r, err := s.CloseAndRecv(); err != nil || !r.GetInstalled() {
		t.Fatalf("InstallSkill: %v %v", r, err)
	}
}

// checkIsolation runs probes as chat A against chat B, the browser user, the
// daemon key and the skills; a probe prints only when it gets through.
func checkIsolation(ctx context.Context, t *testing.T, c pb.SandboxdClient) {
	t.Helper()
	const a, b = "5f0e3c1a-8b2d-4e6f-9a1b-2c3d4e5f6a7b", "7c1d2e3f-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
	resultB := "/tmp/onyx/tool-results/" + b + "/m1_call.txt"
	writeFile(ctx, t, c, "", resultB, []byte("result-b\n"))
	uidB, _ := run(ctx, t, c, bash(b, "echo secret-b > secret.txt; cat "+resultB+" >/dev/null && id -u"))
	if strings.TrimSpace(uidB) == "" {
		t.Fatal("chat B cannot read its tool result")
	}
	var script strings.Builder
	for _, p := range []string{"ls /home/onyx/workspaces", "ls /home/onyx/workspaces/" + b,
		"cat /home/onyx/workspaces/" + b + "/secret.txt", "echo x > /home/onyx/workspaces/" + b + "/planted",
		"ls /tmp/onyx/tool-results", "cat " + resultB, "echo x > " + resultB,
		"ls /home/onyx/homes/" + strings.TrimSpace(uidB), "ls /home/onyx-browser",
		"cat /run/craft-fc/daemon/key", "echo x > /var/lib/onyx/skills/planted"} {
		fmt.Fprintf(&script, "(%s) >/dev/null 2>&1 && echo 'open: %s'\n", p, p)
	}
	out, _ := run(ctx, t, c, bash(a, "id -u\n"+script.String()))
	if fields := strings.Split(strings.TrimSpace(out), "\n"); len(fields) != 1 || out == uidB {
		t.Fatalf("chat A (uid %q, B %q):\n%s", fields[0], strings.TrimSpace(uidB), out)
	}
}
