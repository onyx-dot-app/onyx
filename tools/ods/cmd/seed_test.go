package cmd

import (
	"io"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
)

func TestSeedChats(t *testing.T) {
	for _, action := range []string{"seed", "status", "clear"} {
		t.Run(action, func(t *testing.T) {
			root, calls, env := devtoolBackendRepo(t, "")
			writeFile(t, filepath.Join(root, ".vscode", ".env"), "FROM_FILE=checkout\nSHELL_WINS=file\n")
			t.Setenv("SHELL_WINS", "shell")
			t.Setenv("POSTGRES_DB", "scratch")
			args := []string{"chats", "--user", "wenxi@onyx.app"}
			if action != "seed" {
				args = append(args, "--"+action)
			}
			cmd := NewSeedCommand()
			cmd.SetArgs(args)
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			want := []devtoolCall{{
				Dir:  filepath.Join(root, "backend"),
				Args: []string{"run", "--frozen", "python", "-m", "scripts.chat_history_seeding", "--user=wenxi@onyx.app", "--action=" + action},
			}}
			if got := devtoolCalls(t, calls); !reflect.DeepEqual(got, want) {
				t.Fatalf("got %q, want %q", got, want)
			}
			if got := devtoolReadFile(t, env); got != "FROM_FILE=checkout\nSHELL_WINS=shell\n" {
				t.Fatalf("unexpected environment %q", got)
			}
		})
	}
}

func TestSeedChatsRejectsInvalidArguments(t *testing.T) {
	for _, tc := range []struct {
		args []string
		want string
	}{
		{[]string{"chats"}, "--user"},
		{[]string{"chats", "--user", " "}, "--user"},
		{[]string{"chats", "--user", "wenxi@onyx.app", "--clear", "--status"}, "none of the others"},
	} {
		cmd := NewSeedCommand()
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		cmd.SetArgs(tc.args)
		if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), tc.want) {
			t.Fatalf("%q: expected error containing %q, got %v", tc.args, tc.want, err)
		}
	}
}

func TestSeedEnvironmentUsesSelectedDatabase(t *testing.T) {
	root, _, _ := devtoolBackendRepo(t, "")
	writeFile(t, filepath.Join(root, ".vscode", ".env"), "POSTGRES_PORT=5432\n")
	devtoolUnsetenv(t, "POSTGRES_HOST")
	devtoolUnsetenv(t, "POSTGRES_PORT")
	devtoolUnsetenv(t, "POSTGRES_DB")
	target := devstack.Target{
		Root:  root,
		Ports: map[string]int{"POSTGRES_HOST_PORT": 5433},
		Data:  map[string]string{"POSTGRES_DB": "managed"},
	}
	for _, tc := range []struct{ db, port string }{{"managed", "5433"}, {"scratch", "5432"}} {
		if tc.db == "scratch" {
			t.Setenv("POSTGRES_DB", tc.db)
		}
		env, err := seedEnvironment(target)
		if err != nil {
			t.Fatal(err)
		}
		if db, port := devstack.EnvValue(env, "POSTGRES_DB"), devstack.EnvValue(env, "POSTGRES_PORT"); db != tc.db || port != tc.port {
			t.Fatalf("got %s on %s, want %s on %s", db, port, tc.db, tc.port)
		}
	}
}

func TestSeedChatsCannotBypassAnotherCheckoutsDatabaseLock(t *testing.T) {
	root, calls, _ := devtoolBackendRepo(t, "")
	shared, err := devstack.Open(root, "shared-a", devstack.Shared)
	if err != nil {
		t.Fatal(err)
	}
	if err := shared.WriteState(&devstack.State{Ports: map[string]int{"POSTGRES_HOST_PORT": 15432}}); err != nil {
		t.Fatal(err)
	}
	other := &devstack.Stack{Root: t.TempDir(), Project: "isolated-b", StateDir: filepath.Join(root, ".git", "worktrees", "other", "ods-stack")}
	if err := other.WriteState(&devstack.State{Ports: map[string]int{"POSTGRES_HOST_PORT": 25432}}); err != nil {
		t.Fatal(err)
	}
	dbFakeBinary(t, filepath.Dir(calls), "docker", "exit 1")
	t.Setenv("POSTGRES_HOST", "localhost")
	t.Setenv("POSTGRES_PORT", "25432")
	for _, args := range [][]string{{"chats", "--user", "wenxi@onyx.app"}, {"chats", "--user", "wenxi@onyx.app", "--clear"}} {
		cmd := NewSeedCommand()
		cmd.SetArgs(args)
		cmd.SetErr(io.Discard)
		cmd.SetOut(io.Discard)
		if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), "managed by another checkout") {
			t.Fatalf("expected foreign database refusal, got %v", err)
		}
	}
	if got := devtoolCalls(t, calls); len(got) != 0 {
		t.Fatalf("ran seeder against another checkout: %v", got)
	}
}
