package guestd

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"testing"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/execs"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/files"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

// Each session runs as its own user with its own HOME; a command with no
// session runs as the command user. It needs root to switch users.
func TestSessionCommandsRunAsTheSessionUser(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	dir := t.TempDir()
	for _, d := range []string{filepath.Dir(dir), dir} {
		if err := os.Chmod(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	fs, err := files.New(files.Config{SessionsRoot: filepath.Join(dir, "sessions"), OnyxRoot: filepath.Join(dir, "onyx"),
		Owner: &files.Owner{UID: 1000, GID: 1000},
		SessionUsers: &files.SessionUsers{FirstUID: 20000, HomesRoot: filepath.Join(dir, "homes"),
			Browser: &files.Owner{UID: 900, GID: 900}}})
	if err != nil {
		t.Fatal(err)
	}
	h := newHarness(t, execs.Config{Credential: &syscall.Credential{Uid: 1000, Gid: 1000, Groups: []uint32{}}},
		Config{Files: fs, BaseEnv: map[string]string{"PATH": "/usr/bin:/bin", "HOME": "/home/sandbox"}})
	c := h.initialized()
	ctx := keyed(context.Background())
	runIn := func(session string) string {
		cmd := sh(`echo "$(id -u):$(id -g) $HOME $USER"`)
		cmd.SessionId = session
		s, err := c.Run(ctx, &pb.RunRequest{Command: cmd})
		if err != nil {
			t.Fatal(err)
		}
		return collect(t, s).stdout
	}
	for _, tc := range []struct{ session, want string }{
		{"a", fmt.Sprintf("20000:20000 %s/homes/20000 onyx-20000\n", dir)},
		{"b", fmt.Sprintf("20001:20001 %s/homes/20001 onyx-20001\n", dir)},
		{"a", fmt.Sprintf("20000:20000 %s/homes/20000 onyx-20000\n", dir)},
		{"", "1000:1000 /home/sandbox \n"},
	} {
		if got := runIn(tc.session); got != tc.want {
			t.Errorf("session %q: %q, want %q", tc.session, got, tc.want)
		}
	}
}
