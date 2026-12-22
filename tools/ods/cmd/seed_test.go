package cmd

import (
	"context"
	"errors"
	"io"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
)

func TestSeedChats(t *testing.T) {
	for _, action := range []string{"seed", "status", "clear", "reset"} {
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
				Args: []string{"run", "--frozen", "python", "-m", "onyx.db.seeding.workspace", "--user=wenxi@onyx.app", "--scope=chats", "--preset=populated", "--action=" + action},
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

func TestSeedWorkspaceScopes(t *testing.T) {
	root, calls, _ := devtoolBackendRepo(t, "")
	t.Setenv("POSTGRES_DB", "scratch")
	t.Setenv("POSTGRES_HOST", "localhost")
	devtoolFakeTool(t, filepath.Dir(calls), "uv", `printf '%s\n' '{"total":3}'`)
	for _, tc := range []struct{ scope, preset, action string }{
		{"all", "", "status"},
		{"all", "large", "reset"},
		{"chats", "large", "seed"},
		{"projects", "populated", "seed"},
		{"agents", "restricted", "seed"},
		{"automations", "degraded", "seed"},
		{"skills", "empty", "seed"},
		{"integrations", "degraded", "status"},
		{"plugins", "large", "clear"},
		{"marketplaces", "", "seed"},
		{"admin", "", "clear"},
	} {
		t.Run(tc.scope, func(t *testing.T) {
			args := []string{tc.scope, "--user", "wenxi@onyx.app"}
			if tc.preset != "" {
				args = append(args, "--preset", tc.preset)
			}
			if tc.action != "seed" {
				args = append(args, "--"+tc.action)
			}
			cmd := NewSeedCommand()
			var out strings.Builder
			if tc.action == "reset" {
				args = append(args, "--include-modified")
			}
			cmd.SetOut(&out)
			cmd.SetArgs(args)
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			if out.String() != "{\"total\":3}\n" {
				t.Fatalf("unexpected stdout: %q", out.String())
			}
			scope := tc.scope
			if scope == "marketplaces" {
				scope = "plugins"
			}
			preset := tc.preset
			if preset == "" {
				preset = "populated"
			}
			want := devtoolCall{
				Dir:  filepath.Join(root, "backend"),
				Args: []string{"run", "--frozen", "python", "-m", "onyx.db.seeding.workspace", "--user=wenxi@onyx.app", "--scope=" + scope, "--preset=" + preset, "--action=" + tc.action},
			}
			if tc.action == "reset" {
				want.Args = append(want.Args, "--include-modified")
			}
			got := devtoolCalls(t, calls)
			if len(got) == 0 || !reflect.DeepEqual(got[len(got)-1], want) {
				t.Fatalf("expected last invocation %q, got %q", want, got)
			}
		})
	}
}

func TestSeedRejectsInvalidArguments(t *testing.T) {
	for _, tc := range []struct {
		args []string
		want string
	}{
		{[]string{"chats"}, "--user"},
		{[]string{"all", "--user", "wenxi@onyx.app", "--reset", "--clear"}, "none of the others"},
		{[]string{"all", "--user", "wenxi@onyx.app", "--include-modified"}, "--include-modified"},
		{[]string{"skills", "--user", "wenxi@onyx.app", "--clear", "--include-modified"}, "--include-modified"},
		{[]string{"all", "--user", "wenxi@onyx.app", "--preset", "unknown"}, "--preset"},
		{[]string{"agents", "--user", "wenxi@onyx.app", "--clear", "--status"}, "none of the others"},
		{[]string{"unknown", "--user", "wenxi@onyx.app"}, "unknown command"},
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

func TestSeedChatsChecksSharedServerDatabaseOwner(t *testing.T) {
	root, calls, _ := devtoolBackendRepo(t, "")
	other := &devstack.Stack{Root: devtoolRepo(t), Project: "data-other", StateDir: filepath.Join(t.TempDir(), "ods-stack-own-data"), Mode: devstack.OwnData, Registry: runtimeRegistry()}
	t.Chdir(root)
	if err := other.WriteState(&devstack.State{Servers: devstack.ServersProject, RedisDB: 16, Ports: map[string]int{"POSTGRES_HOST_PORT": 5432}}); err != nil {
		t.Fatal(err)
	}
	release, err := other.LockInfrastructure(context.Background(), 0)
	if err != nil {
		t.Fatal(err)
	}
	release()
	dbFakeBinary(t, filepath.Dir(calls), "docker", `if [ "$2" = "ods-servers-relational_db-1" ]; then echo "0.0.0.0:25432"; else exit 1; fi`)
	writeFile(t, filepath.Join(root, ".vscode", ".env"), "POSTGRES_HOST=localhost\nPOSTGRES_PORT=25432\n")
	t.Setenv("POSTGRES_HOST", "localhost")
	t.Setenv("POSTGRES_PORT", "25432")
	t.Setenv("POSTGRES_DB", "data_other")
	for _, phase := range []string{"running", "down"} {
		if phase == "down" {
			// Down clears the live binding but leaves this database on the shared volume.
			if err := other.WriteState(&devstack.State{Phase: devstack.PhaseStopped}); err != nil {
				t.Fatal(err)
			}
		}
		for _, flags := range [][]string{nil, {"--clear"}, {"--status"}} {
			cmd := NewSeedCommand()
			cmd.SetArgs(append([]string{"chats", "--user", "wenxi@onyx.app"}, flags...))
			cmd.SetErr(io.Discard)
			cmd.SetOut(io.Discard)
			if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), "managed by another checkout") {
				t.Fatalf("%s %v: expected foreign own-data refusal, got %v", phase, flags, err)
			}
		}
	}
	if got := devtoolCalls(t, calls); len(got) != 0 {
		t.Fatalf("ran seeder against another checkout: %v", got)
	}
	t.Setenv("POSTGRES_DB", "devseed_19860_scratch")
	cmd := NewSeedCommand()
	cmd.SetArgs([]string{"chats", "--user", "wenxi@onyx.app"})
	if err := cmd.Execute(); err != nil {
		t.Fatalf("unmanaged scratch database: %v", err)
	}
	if got := devtoolCalls(t, calls); len(got) != 1 {
		t.Fatalf("expected one invocation for unmanaged scratch, got %v", got)
	}
}

func TestSeedScratchLeavesStoppedOwnerAlone(t *testing.T) {
	_, calls, _ := devtoolBackendRepo(t, "")
	target, err := resolveRuntimeTarget()
	if err != nil {
		t.Fatal(err)
	}
	other := &devstack.Stack{Root: devtoolRepo(t), Project: target.Project, StateDir: filepath.Join(t.TempDir(), "ods-stack"), Registry: runtimeRegistry()}
	t.Chdir(target.Root)
	if err := other.WriteState(&devstack.State{Phase: devstack.PhaseStopped, Ports: map[string]int{"POSTGRES_HOST_PORT": 15432}}); err != nil {
		t.Fatal(err)
	}
	release, err := other.LockInfrastructure(context.Background(), 0)
	if err != nil {
		t.Fatal(err)
	}
	release()
	path := filepath.Join(other.Registry.Dir, "projects", devstack.ProjectName(target.Project), "owner.json")
	before := devtoolReadFile(t, path)
	dbFakeBinary(t, filepath.Dir(calls), "docker", "exit 1")
	t.Setenv("POSTGRES_HOST", "localhost")
	t.Setenv("POSTGRES_PORT", "25432")
	t.Setenv("POSTGRES_DB", "devseed_19860_scratch")
	for _, flags := range [][]string{{"--status"}, nil, {"--clear"}} {
		cmd := NewSeedCommand()
		cmd.SetArgs(append([]string{"chats", "--user", "wenxi@onyx.app"}, flags...))
		if err := cmd.Execute(); err != nil {
			t.Fatal(err)
		}
		if after := devtoolReadFile(t, path); after != before {
			t.Fatalf("%v changed owner from %s to %s", flags, before, after)
		}
	}
}

func TestSeedRefusesLibpqDestinationOverrides(t *testing.T) {
	for _, key := range []string{"PGHOSTADDR", "PGSERVICE"} {
		t.Run(key, func(t *testing.T) {
			_, calls, _ := devtoolBackendRepo(t, "")
			t.Setenv("POSTGRES_HOST", "localhost")
			t.Setenv(key, "192.0.2.1")
			cmd := NewSeedCommand()
			cmd.SetArgs([]string{"chats", "--user", "wenxi@onyx.app", "--status"})
			cmd.SetErr(io.Discard)
			cmd.SetOut(io.Discard)
			if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), key) {
				t.Fatalf("expected %s refusal, got %v", key, err)
			}
			if len(devtoolCalls(t, calls)) != 0 {
				t.Fatal("ran seeder with a libpq override")
			}
		})
	}
}

func TestSeedRejectsAmbiguousDatabaseURLs(t *testing.T) {
	for _, tc := range []struct{ key, value string }{
		{"POSTGRES_DB", "postgres?host=127.0.0.1&port=25432"},
		{"POSTGRES_DB", "data%5fother"},
		{"POSTGRES_USER", "postgres@localhost:25432/postgres?x="},
	} {
		t.Run(tc.key, func(t *testing.T) {
			root, calls, _ := devtoolBackendRepo(t, "")
			t.Setenv("POSTGRES_HOST", "localhost")
			t.Setenv("POSTGRES_PORT", "15432")
			devtoolUnsetenv(t, tc.key)
			writeFile(t, filepath.Join(root, ".vscode", ".env"), tc.key+"="+tc.value+"\n")
			cmd := NewSeedCommand()
			cmd.SetArgs([]string{"chats", "--user", "wenxi@onyx.app", "--clear"})
			cmd.SetErr(io.Discard)
			cmd.SetOut(io.Discard)
			if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), tc.key) || strings.Contains(err.Error(), tc.value) {
				t.Fatalf("expected a refusal naming only %s, got %v", tc.key, err)
			}
			if len(devtoolCalls(t, calls)) != 0 {
				t.Fatal("ran seeder with ambiguous connection fields")
			}
		})
	}
}

func TestSeedHoldsSharedServerLockUntilFinished(t *testing.T) {
	root, calls, _ := devtoolBackendRepo(t, "")
	owner, err := devstack.Open(root, "data-own", devstack.OwnData)
	if err != nil {
		t.Fatal(err)
	}
	owner.Registry = runtimeRegistry()
	if err := owner.WriteState(&devstack.State{Phase: devstack.PhaseStopped}); err != nil {
		t.Fatal(err)
	}
	release, err := owner.LockInfrastructure(context.Background(), 0)
	if err != nil {
		t.Fatal(err)
	}
	release()
	dbFakeBinary(t, filepath.Dir(calls), "docker", `if [ "$2" = "ods-servers-relational_db-1" ]; then echo "0.0.0.0:25432"; else exit 1; fi`)
	target, err := resolveRuntimeTarget()
	if err != nil {
		t.Fatal(err)
	}
	servers := &devstack.Stack{StateDir: filepath.Join(owner.Registry.Dir, "projects", devstack.ProjectName(devstack.ServersProject))}
	for _, database := range []string{"data_own", "scratch"} {
		t.Run(database, func(t *testing.T) {
			env := []string{"POSTGRES_HOST=localhost", "POSTGRES_PORT=25432", "POSTGRES_DB=" + database}
			finish, err := lockSeedDatabase(target, env, true)
			if err != nil {
				t.Fatal(err)
			}
			down, err := servers.Lock(context.Background(), "last user down", 0)
			finish()
			if err == nil {
				down()
				t.Fatal("the last user could stop Postgres during seeding")
			}
			if !errors.Is(err, devstack.ErrLocked) {
				t.Fatal(err)
			}
			down, err = servers.Lock(context.Background(), "last user down", 0)
			if err != nil {
				t.Fatal(err)
			}
			down()
		})
	}
}
