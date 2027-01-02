//go:build !windows

package cmd

import (
	"context"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
)

func TestOwnDataFlagSelectsOwnDataStacksAndExcludesIsolation(t *testing.T) {
	stackTestRepo(t)
	restoreLogger(t)
	original := rootOwnData
	t.Cleanup(func() { rootOwnData = original })

	root := NewRootCommand()
	root.SetOut(io.Discard)
	root.SetArgs([]string{"--own-data"})
	if err := root.Execute(); err != nil {
		t.Fatal(err)
	}
	stack, _ := openStack(nil)
	if stack.Mode != devstack.OwnData || !strings.HasPrefix(stack.Project, "data-") {
		t.Fatalf("--own-data opened %s stack %s", stack.Mode, stack.Project)
	}

	root = NewRootCommand()
	root.SetOut(io.Discard)
	root.SetErr(io.Discard)
	root.SetArgs([]string{"--own-data", "--isolated", "stack", "plan"})
	if err := root.Execute(); err == nil || !strings.Contains(err.Error(), "none of the others can be") {
		t.Fatalf("--own-data with --isolated: %v", err)
	}
}

func TestStackProviderStartsServersWithoutRecreatingThem(t *testing.T) {
	root, calls := stackTestRepo(t)
	envPath := filepath.Join(root, ".vscode", ".env")
	if err := os.MkdirAll(filepath.Dir(envPath), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(envPath, []byte(legacyEndpointVar+"=http://localhost:9004\nKEEP=1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	devtoolFakeTool(t, filepath.Dir(calls["docker"]), "docker", `
for arg; do
  case "$arg" in /*.yml) while IFS= read -r line; do printf '%s\n' "$line"; done < "$arg" > "$0.override";; esac
done
exit 0
`)
	_, provider := openStack(nil)

	ports := map[string]int{"POSTGRES_HOST_PORT": 5600, "REDIS_HOST_PORT": 6400, "OPENSEARCH_HOST_PORT": 9300, "OBJECT_STORE_HOST_PORT": 9100}
	if err := provider.ServersUp(context.Background(), devstack.ServersProject, ports); err != nil {
		t.Fatal(err)
	}
	docker := devtoolCalls(t, calls["docker"])
	if len(docker) != 1 {
		t.Fatalf("docker calls %v", docker)
	}
	args := docker[0].Args
	for _, want := range []string{"-p", devstack.ServersProject, "up", "--wait", "--no-recreate", "relational_db", "cache", "opensearch", "object-store"} {
		if !slices.Contains(args, want) {
			t.Errorf("servers compose up lacks %q: %v", want, args)
		}
	}
	if slices.Contains(args, "inference_model_server") || slices.Contains(args, "indexing_model_server") {
		t.Errorf("servers compose up starts a model server: %v", args)
	}
	if env := devtoolReadFile(t, envPath); env != "KEEP=1\n" {
		t.Errorf("the servers run the object store only, but .vscode/.env keeps the legacy endpoint:\n%s", env)
	}
	override := devtoolReadFile(t, strings.TrimSuffix(calls["docker"], ".calls")+".override")
	for _, want := range []string{"max_connections=1000", "jit=off", "--databases 256"} {
		if !strings.Contains(override, want) {
			t.Errorf("servers override lacks %q:\n%s", want, override)
		}
	}
}

func TestStackProviderPreparesTheStackDatabaseAndRedisDatabases(t *testing.T) {
	_, calls := stackTestRepo(t)
	_, provider := openStack(nil)
	data := map[string]string{"POSTGRES_DB": "data_feature", "REDIS_DB_NUMBER": "16", "REDIS_DB_NUMBER_CELERY_RESULT_BACKEND": "17", "REDIS_DB_NUMBER_CELERY": "18"}

	if err := provider.PrepareData(context.Background(), devstack.ServersProject, data, true); err != nil {
		t.Fatal(err)
	}
	var sql, flushed []string
	for _, c := range devtoolCalls(t, calls["docker"]) {
		switch {
		case slices.Contains(c.Args, "psql"):
			sql = append(sql, c.Args[len(c.Args)-1])
		case slices.Contains(c.Args, "FLUSHDB"):
			flushed = append(flushed, c.Args[slices.Index(c.Args, "-n")+1])
		}
	}
	if len(sql) != 2 || !strings.Contains(sql[0], "datname = 'data_feature'") || sql[1] != `CREATE DATABASE "data_feature"` {
		t.Errorf("psql statements %q", sql)
	}
	if !slices.Equal(flushed, []string{"16", "17", "18"}) {
		t.Errorf("emptied Redis databases %v", flushed)
	}

	if err := os.Remove(calls["docker"]); err != nil {
		t.Fatal(err)
	}
	if err := provider.PrepareData(context.Background(), devstack.ServersProject, data, false); err != nil {
		t.Fatal(err)
	}
	for _, c := range devtoolCalls(t, calls["docker"]) {
		if slices.Contains(c.Args, "FLUSHDB") {
			t.Errorf("Redis databases emptied without flushRedis: %v", c.Args)
		}
	}
}

func TestStackCommandWarnsWhenOwnDataIsMissing(t *testing.T) {
	root, _ := stackTestRepo(t)
	own, err := devstack.Open(root, "", devstack.OwnData)
	if err != nil {
		t.Fatal(err)
	}
	if err := own.WriteState(&devstack.State{Servers: devstack.ServersProject, RedisDB: 16}); err != nil {
		t.Fatal(err)
	}
	logs := dbCaptureLog(t)
	openStack(nil)
	if !strings.Contains(logs.String(), "add --own-data") {
		t.Fatalf("no warning about the own-data stack:\n%s", logs.String())
	}
}

func TestProjectInCheckoutFindsAnOwnDataStackByItsCanonicalName(t *testing.T) {
	root, _ := stackTestRepo(t)
	original := rootOwnData
	t.Cleanup(func() { rootOwnData = original })
	rootOwnData = true
	stack, err := devstack.Open(root, "my_stack", devstack.OwnData)
	if err != nil {
		t.Fatal(err)
	}
	if err := stack.WriteState(&devstack.State{}); err != nil {
		t.Fatal(err)
	}
	if !projectInCheckout("my_stack") {
		t.Fatal("--project my_stack does not select the own-data stack my-stack of this checkout")
	}
}
