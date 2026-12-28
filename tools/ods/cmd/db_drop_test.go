package cmd

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
)

func TestRunDBDrop_recreatesTheDatabaseFromTemplate1(t *testing.T) {
	binDir := dbSetup(t)
	t.Setenv("POSTGRES_USER", "alice")
	t.Setenv("POSTGRES_PASSWORD", "s3cret")
	t.Setenv("POSTGRES_DB", "onyx_test")
	container, calls := dbFakeDocker(t, binDir, "")

	if err := runDBDrop(&DBDropOptions{Yes: true}); err != nil {
		t.Fatalf("runDBDrop failed: %v", err)
	}

	psql := func(sql string) []string {
		return []string{"exec", "-i", "-e", "PGPASSWORD=s3cret", container, "psql", "-U", "alice", "-d", "template1", "-c", sql}
	}
	dbAssertCalls(t, dbDockerExecs(calls()), [][]string{
		psql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'onyx_test' AND pid <> pg_backend_pid();"),
		psql(`DROP DATABASE IF EXISTS "onyx_test";`),
		psql(`CREATE DATABASE "onyx_test";`),
	})
}

func TestRunDBDrop_continuesWhenTerminatingConnectionsFails(t *testing.T) {
	binDir := dbSetup(t)
	_, calls := dbFakeDocker(t, binDir, `case "$*" in *pg_terminate_backend*) exit 1;; esac`)
	logs := dbCaptureLog(t)

	if err := runDBDrop(&DBDropOptions{Yes: true}); err != nil {
		t.Fatalf("runDBDrop failed: %v", err)
	}

	execs := dbDockerExecs(calls())
	if len(execs) != 3 {
		t.Fatalf("expected terminate, drop and create, got:\n%s", dbFormatCalls(execs))
	}
	if !strings.Contains(logs.String(), "Failed to terminate connections (this may be okay)") {
		t.Fatalf("expected a warning about the connections, got %q", logs.String())
	}
}

func TestRunDBDrop_recreatesOnlyTheSchema(t *testing.T) {
	binDir := dbSetup(t)
	container, calls := dbFakeDocker(t, binDir, "")

	if err := runDBDrop(&DBDropOptions{Yes: true, Schema: "tenant_abc"}); err != nil {
		t.Fatalf("runDBDrop failed: %v", err)
	}

	psql := func(sql string) []string {
		return []string{"exec", "-i", "-e", "PGPASSWORD=password", container, "psql", "-U", "postgres", "-d", "postgres", "-c", sql}
	}
	dbAssertCalls(t, dbDockerExecs(calls()), [][]string{
		psql("DROP SCHEMA IF EXISTS tenant_abc CASCADE;"),
		psql("CREATE SCHEMA tenant_abc;"),
	})
}

func TestRunDBDrop_rejectsUnsafeIdentifiersBeforeRunningSQL(t *testing.T) {
	cases := []struct {
		name     string
		schema   string
		database string
		wantErr  string
	}{
		{"schema", "public; DROP TABLE users", "", "Invalid schema name: public; DROP TABLE users"},
		{"database", "", "onyx-prod", "Invalid database name: onyx-prod"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			binDir := dbSetup(t)
			t.Setenv("POSTGRES_DB", c.database)
			_, calls := dbFakeDocker(t, binDir, "")

			err := runDBDrop(&DBDropOptions{Yes: true, Schema: c.schema})

			if err == nil || err.Error() != c.wantErr {
				t.Fatalf("expected %q, got %v", c.wantErr, err)
			}
			if execs := dbDockerExecs(calls()); len(execs) != 0 {
				t.Fatalf("expected no SQL to run, got:\n%s", dbFormatCalls(execs))
			}
		})
	}
}

func TestRunDBDrop_stopsAtTheFirstFailedStatement(t *testing.T) {
	cases := []struct {
		name      string
		schema    string
		failOn    string
		wantErr   string
		wantExecs int
	}{
		{"drop database", "", "DROP DATABASE", "Failed to drop database: exit status 3", 2},
		{"create database", "", "CREATE DATABASE", "Failed to create database: exit status 3", 3},
		{"drop schema", "tenant", "DROP SCHEMA", "Failed to drop schema: exit status 3", 1},
		{"create schema", "tenant", "CREATE SCHEMA", "Failed to create schema: exit status 3", 2},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			binDir := dbSetup(t)
			_, calls := dbFakeDocker(t, binDir, `case "$*" in *"`+c.failOn+`"*) exit 3;; esac`)

			err := runDBDrop(&DBDropOptions{Yes: true, Schema: c.schema})

			if err == nil || err.Error() != c.wantErr {
				t.Fatalf("expected %q, got %v", c.wantErr, err)
			}
			if execs := dbDockerExecs(calls()); len(execs) != c.wantExecs {
				t.Fatalf("expected %d statements, got:\n%s", c.wantExecs, dbFormatCalls(execs))
			}
		})
	}
}

func TestDBCommands_rejectExplicitNetworkHostBeforeMutation(t *testing.T) {
	for _, operation := range []string{"drop", "dump", "restore"} {
		t.Run(operation, func(t *testing.T) {
			binDir := dbSetup(t)
			t.Setenv("POSTGRES_HOST", "remote.example")
			_, calls := dbFakeDocker(t, binDir, "")
			var err error
			switch operation {
			case "drop":
				err = runDBDrop(&DBDropOptions{Yes: true})
			case "dump":
				err = runDBDump(&DBDumpOptions{Format: "custom", Output: filepath.Join(t.TempDir(), "backup.dump")})
			case "restore":
				input := filepath.Join(t.TempDir(), "backup.dump")
				dbWriteSnapshot(t, input)
				err = runDBRestore(input, &DBRestoreOptions{Yes: true})
			}
			if err == nil || !strings.Contains(err.Error(), "POSTGRES_HOST") {
				t.Fatalf("expected an explicit network-target error, got %v", err)
			}
			if got := calls(); len(got) != 0 {
				t.Fatalf("network intent must not select a Docker container: %v", got)
			}
		})
	}
}

func TestDBDropUsesSavedProjectAndPrivateCredentials(t *testing.T) {
	binDir := dbSetup(t)
	root, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	stack, err := devstack.Open(root, "saved-data", devstack.Isolated)
	if err != nil {
		t.Fatal(err)
	}
	if err := stack.WriteState(&devstack.State{}); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, ".vscode"), 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, ".vscode", ".env"), []byte("POSTGRES_USER=file_user\nPOSTGRES_PASSWORD=file-secret\nPOSTGRES_DB=file_db\n"), 0600); err != nil {
		t.Fatal(err)
	}
	container, calls := dbFakeDocker(t, binDir, "")
	logs := dbCaptureLog(t)
	if err := runDBDrop(&DBDropOptions{Yes: true}); err != nil {
		t.Fatal(err)
	}
	if container != "saved-data-relational_db-1" {
		t.Fatalf("wrong saved target %s", container)
	}
	for _, call := range dbDockerExecs(calls()) {
		line := strings.Join(call, " ")
		if !strings.Contains(line, "saved-data-relational_db-1 psql -U file_user") || !strings.Contains(line, "PGPASSWORD=file-secret") {
			t.Fatalf("wrong selected target or private credential: %v", call)
		}
	}
	if strings.Contains(logs.String(), "file-secret") {
		t.Fatal("database secret leaked into logs")
	}
}

func TestDBMutationsRejectAnotherManagedOwner(t *testing.T) {
	for _, operation := range []string{"drop", "restore", "upgrade"} {
		t.Run(operation, func(t *testing.T) {
			binDir := dbSetup(t)
			root, err := os.Getwd()
			if err != nil {
				t.Fatal(err)
			}
			stack, err := devstack.Open(root, "foreign-data", devstack.Isolated)
			if err != nil {
				t.Fatal(err)
			}
			if err := stack.WriteState(&devstack.State{Root: t.TempDir()}); err != nil {
				t.Fatal(err)
			}
			_, calls := dbFakeDocker(t, binDir, "")
			switch operation {
			case "drop":
				err = runDBDrop(&DBDropOptions{Yes: true})
			case "restore":
				input := filepath.Join(t.TempDir(), "backup.dump")
				dbWriteSnapshot(t, input)
				err = runDBRestore(input, &DBRestoreOptions{Yes: true})
			case "upgrade":
				err = runDBUpgrade("head", &MigrateOptions{})
			}
			if err == nil || !strings.Contains(err.Error(), "managed by another checkout") {
				t.Fatalf("expected owner refusal, got %v", err)
			}
			if got := dbDockerExecs(calls()); len(got) != 0 {
				t.Fatalf("mutated another owner's database: %v", got)
			}
		})
	}
}

func TestDBDropOfAnOwnDataStackUsesItsDatabaseOnTheServers(t *testing.T) {
	binDir := dbSetup(t)
	rootIsolated, rootOwnData = false, true
	t.Cleanup(func() { rootOwnData = false })
	root, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	stack, err := devstack.Open(root, "", devstack.OwnData)
	if err != nil {
		t.Fatal(err)
	}
	if err := stack.WriteState(&devstack.State{Servers: devstack.ServersProject, RedisDB: 16, Ports: map[string]int{"POSTGRES_HOST_PORT": 5600}}); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(root, ".vscode"), 0755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, ".vscode", ".env"), []byte("POSTGRES_DB=stale_db\n"), 0600); err != nil {
		t.Fatal(err)
	}
	_, calls := dbFakeDocker(t, binDir, "")
	if err := runDBDrop(&DBDropOptions{Yes: true}); err != nil {
		t.Fatal(err)
	}
	database := strings.ReplaceAll(stack.Project, "-", "_")
	execs := dbDockerExecs(calls())
	if len(execs) == 0 {
		t.Fatal("no database statements ran")
	}
	for _, call := range execs {
		line := strings.Join(call, " ")
		if !strings.Contains(line, devstack.ServersProject+"-relational_db-1") || strings.Contains(line, "stale_db") {
			t.Fatalf("drop did not target the stack's database on the servers: %v", call)
		}
	}
	if last := strings.Join(execs[len(execs)-1], " "); !strings.Contains(last, `CREATE DATABASE "`+database+`"`) {
		t.Fatalf("recreated %q, want %s", last, database)
	}
}

func TestDBCommandsRefuseAnOwnDataStackWithoutItsData(t *testing.T) {
	binDir := dbSetup(t)
	rootIsolated, rootOwnData = false, true
	t.Cleanup(func() { rootOwnData = false })
	root, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	stack, err := devstack.Open(root, "", devstack.OwnData)
	if err != nil {
		t.Fatal(err)
	}
	// An interrupted first up records the servers before the data.
	if err := stack.WriteState(&devstack.State{Servers: devstack.ServersProject, Ports: map[string]int{"POSTGRES_HOST_PORT": 5600}}); err != nil {
		t.Fatal(err)
	}
	_, calls := dbFakeDocker(t, binDir, "")
	for name, run := range map[string]func() error{
		"drop":    func() error { return runDBDrop(&DBDropOptions{Yes: true}) },
		"upgrade": func() error { return runDBUpgrade("head", &MigrateOptions{}) },
	} {
		if err := run(); err == nil || !strings.Contains(err.Error(), "ods --own-data stack up") {
			t.Errorf("%s without the stack's data: %v", name, err)
		}
	}
	t.Setenv("POSTGRES_HOST", "localhost")
	t.Setenv("POSTGRES_PORT", "5600")
	if err := runDBUpgrade("head", &MigrateOptions{}); err == nil || !strings.Contains(err.Error(), "ods --own-data stack up") {
		t.Errorf("upgrade through the servers' loopback port without the stack's data: %v", err)
	}
	if execs := dbDockerExecs(calls()); len(execs) != 0 {
		t.Fatalf("database statements ran without the stack's data: %v", execs)
	}
}
