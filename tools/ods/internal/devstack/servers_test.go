//go:build !windows

package devstack

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/gittest"
)

// newOwnDataStack opens the own-data stack of a new checkout.
func newOwnDataStack(t *testing.T, registryDir string) *Stack {
	t.Helper()
	s, err := Open(newTestStack(t, registryDir).Root, "", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	s.Registry = &Registry{Dir: registryDir}
	t.Cleanup(func() {
		if err := s.stopServices(2 * time.Second); err != nil {
			t.Errorf("stack cleanup: %v", err)
		}
	})
	return s
}

func serversProvider() *fakeProvider {
	return &fakeProvider{services: []string{"api"}, serversPorts: []PortRequest{
		{Name: "POSTGRES_HOST_PORT", Preferred: testBasePort + 600},
		{Name: "REDIS_HOST_PORT", Preferred: testBasePort + 610},
	}}
}

func envFile(t *testing.T, s *Stack) []string {
	t.Helper()
	env, err := LoadEnvFile(filepath.Join(s.Root, ".vscode", ".env"))
	if err != nil {
		t.Fatal(err)
	}
	return env
}

func TestOwnDataStacksShareTheServersWithSeparateData(t *testing.T) {
	registry := t.TempDir()
	a := newOwnDataStack(t, registry)
	b := newOwnDataStack(t, registry)
	provider := serversProvider()
	compose := fakeModelServerDown(t)

	mustUp(t, a, provider)
	mustUp(t, b, provider)
	stA, _ := a.ReadState()
	stB, _ := b.ReadState()
	if stA.Servers != ServersProject || stB.Servers != ServersProject {
		t.Fatalf("stacks do not record the shared servers: %+v %+v", stA, stB)
	}
	port := stA.Ports["POSTGRES_HOST_PORT"]
	if port == 0 || stB.Ports["POSTGRES_HOST_PORT"] != port {
		t.Fatalf("stacks use different Postgres servers: %v %v", stA.Ports, stB.Ports)
	}
	if got := leaseNames(t, a.Registry, sharedProjectDir(a.Registry, ServersProject)); got["POSTGRES_HOST_PORT"] != port {
		t.Fatalf("the servers do not own their port leases: %v", got)
	}
	if leaseNames(t, a.Registry, a.StateDir)["POSTGRES_HOST_PORT"] != 0 {
		t.Fatal("an own-data stack leases a Postgres port of its own")
	}
	if stA.RedisDB != redisFirstDB || stB.RedisDB != redisFirstDB+redisDBsPerStack {
		t.Fatalf("Redis databases = %d and %d, want %d and %d", stA.RedisDB, stB.RedisDB, redisFirstDB, redisFirstDB+redisDBsPerStack)
	}
	if provider.serversUps != 2 {
		t.Fatalf("servers starts = %d, want one per up", provider.serversUps)
	}
	dbA, dbB := ownDataEnv(a.Project, stA.RedisDB)["POSTGRES_DB"], ownDataEnv(b.Project, stB.RedisDB)["POSTGRES_DB"]
	if dbA == dbB || !slices.Equal(provider.databases, []string{dbA, dbB}) || !slices.Equal(provider.flushed, []string{"16", "19"}) {
		t.Fatalf("databases %v and emptied Redis databases %v", provider.databases, provider.flushed)
	}

	for _, s := range []*Stack{a, b} {
		st, _ := s.ReadState()
		env, fileEnv, err := s.serviceEnv(provider, st, Options{})
		if err != nil {
			t.Fatal(err)
		}
		for key, want := range ownDataEnv(s.Project, st.RedisDB) {
			if got := EnvValue(env.With(fileEnv), key); got != want {
				t.Errorf("%s service %s = %q, want %q", s.Project, key, got, want)
			}
			if got := EnvValue(envFile(t, s), key); got != want {
				t.Errorf("%s .vscode/.env %s = %q, want %q", s.Project, key, got, want)
			}
		}
	}
	if status, err := a.Status(); err != nil || status.Servers != ServersProject || status.Data["POSTGRES_DB"] != dbA {
		t.Fatalf("status does not name the servers and the data: %+v %v", status, err)
	}

	if err := a.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	if slices.Contains(compose.projects, ServersProject) {
		t.Fatal("down of one stack stopped the servers that another stack uses")
	}
	if st, _ := a.ReadState(); st.Servers != "" || st.RedisDB != 0 {
		t.Fatalf("a stack that is down still records the servers: %+v", st)
	}
	// Docker can be unavailable during lookup. The shared server's active
	// lease still identifies the port of a's retained database.
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "docker"), []byte("#!/bin/sh\nexit 1\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	owner, found, err := ResolveNamedDatabaseTarget(b.Root, port, dbA, b.Registry)
	if err != nil || !found || owner.OwnerRoot != a.Root || owner.Data != nil || owner.Servers != "" {
		t.Fatalf("lost retained owner or restored its application binding: %+v %v %v", owner, found, err)
	}
	if err := b.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{ServersProject}) || compose.volumes[0] {
		t.Fatalf("down of the last user did not stop the servers and keep their volumes: %v %v", compose.projects, compose.volumes)
	}
	if got := leaseNames(t, b.Registry, sharedProjectDir(b.Registry, ServersProject)); len(got) != 0 {
		t.Fatalf("servers leases after the last down = %v", got)
	}
	if _, found, err := ResolveNamedDatabaseTarget(b.Root, port, dbA, b.Registry); err != nil || found {
		t.Fatalf("claimed released shared server port: %v %v", found, err)
	}
}

func TestOwnDataStackEmptiesItsRedisDatabasesOnlyWhenItTakesThem(t *testing.T) {
	registry := t.TempDir()
	stack := newOwnDataStack(t, registry)
	provider := serversProvider()
	fakeModelServerDown(t)

	mustUp(t, stack, provider)
	mustUp(t, stack, provider)
	if !slices.Equal(provider.flushed, []string{"16"}) {
		t.Fatalf("emptied Redis databases = %v; a second up emptied the stack's own queues", provider.flushed)
	}
	if err := stack.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	mustUp(t, stack, provider)
	if !slices.Equal(provider.flushed, []string{"16", "16"}) {
		t.Fatalf("emptied Redis databases = %v; up after down kept the keys of an earlier user", provider.flushed)
	}
}

func TestOtherModesDropOnlyTheOwnDataSettingsThatTheStackWrote(t *testing.T) {
	stack := newTestStack(t, t.TempDir())
	own, err := Open(stack.Root, "", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(stack.Root, ".vscode", ".env")
	st := &State{Project: stack.Project, Ports: map[string]int{"POSTGRES_HOST_PORT": 5432}}
	write := func(values map[string]string) []string {
		t.Helper()
		content := "KEEP=1\n"
		for key, value := range values {
			content += key + "=" + value + "\n"
		}
		if err := os.WriteFile(path, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, _, err := stack.serviceEnv(&fakeProvider{}, st, Options{}); err != nil {
			t.Fatal(err)
		}
		return envFile(t, stack)
	}

	env := write(ownDataEnv(own.Project, redisFirstDB))
	for _, key := range ownDataKeys {
		if got := EnvValue(env, key); got != "" {
			t.Errorf("%s = %q after a stack without own data wrote the env file", key, got)
		}
	}
	env = write(map[string]string{"POSTGRES_DB": "custom", "REDIS_DB_NUMBER": "16", "S3_FILE_STORE_BUCKET_NAME": "my-bucket"})
	for key, want := range map[string]string{"KEEP": "1", "POSTGRES_DB": "custom", "REDIS_DB_NUMBER": "16", "S3_FILE_STORE_BUCKET_NAME": "my-bucket"} {
		if got := EnvValue(env, key); got != want {
			t.Errorf("%s = %q, want the value that no own-data stack wrote kept", key, got)
		}
	}
	edited := ownDataEnv(own.Project, redisFirstDB)
	edited["REDIS_DB_NUMBER"] = "2"
	env = write(edited)
	for _, key := range []string{"REDIS_DB_NUMBER", "REDIS_DB_NUMBER_CELERY_RESULT_BACKEND", "REDIS_DB_NUMBER_CELERY"} {
		if got := EnvValue(env, key); got != edited[key] {
			t.Errorf("%s = %q, want %q: an edited Redis range stays whole", key, got, edited[key])
		}
	}
}

func TestOwnDataNamesAreValidForEachServer(t *testing.T) {
	stack := newOwnDataStack(t, t.TempDir())
	if !strings.HasPrefix(stack.Project, "data-") || stack.StateDir == "" || filepath.Base(stack.StateDir) != ownDataStateDirName {
		t.Fatalf("own-data stack %+v", stack)
	}
	isolated, err := Open(stack.Root, "", Isolated)
	if err != nil || isolated.Project == stack.Project {
		t.Fatalf("own-data and isolated stacks of one worktree share project %s: %v", stack.Project, err)
	}
	data := ownDataEnv(stack.Project, redisFirstDB)
	if db := data["POSTGRES_DB"]; strings.ContainsAny(db, "-") || db[0] < 'a' || db[0] > 'z' {
		t.Errorf("database %q is not a plain Postgres identifier", db)
	}
	if bucket := data["S3_FILE_STORE_BUCKET_NAME"]; strings.Contains(bucket, "_") || len(bucket) > 63 {
		t.Errorf("bucket %q is not a valid S3 bucket name", bucket)
	}
	for _, project := range []string{"9data", "_data", "data-", "a", "postgres", "template0", "template1"} {
		if _, err := Open(stack.Root, project, OwnData); err == nil {
			t.Errorf("own-data project %q was accepted", project)
		}
	}
	dash, err := Open(stack.Root, "feature-one", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	underscore, err := Open(stack.Root, "feature_one", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	if dash.Project != underscore.Project {
		t.Errorf("projects %q and %q name the same database and bucket", dash.Project, underscore.Project)
	}
}

func TestOwnDataStackUsesTheModelServerWhileTheServersRun(t *testing.T) {
	running := map[string]bool{ServersProject: true}
	fakeRunningProjects(t, running)
	used := usesModelServer("ods-model-server-test")
	st := &State{Project: "data-x", Servers: ServersProject, ModelServer: "ods-model-server-test"}
	if ok, err := used(st); err != nil || !ok {
		t.Fatalf("an own-data stack on running servers does not use the model server: %v %v", ok, err)
	}
	running[ServersProject] = false
	if ok, _ := used(st); ok {
		t.Fatal("an own-data stack on stopped servers still uses the model server")
	}
}

func TestInventoryShowsOwnDataStacksOnTheServers(t *testing.T) {
	m := &fakeMachine{}
	common := "/repo/.git"
	m.worktree("/repo/feature", "feature")
	st := &State{Project: "data-feature-1", Root: "/repo/feature", Phase: PhaseStopped, Servers: ServersProject, RedisDB: redisFirstDB, Ports: map[string]int{}}
	m.states = []stateRecord{{Dir: filepath.Join(common, "worktrees", "feature", ownDataStateDirName), State: st}}
	m.containers = onyxContainers(ServersProject, "/repo/main", true, time.Now())
	in := m.input()
	in.Volumes = map[string]int{ServersProject: 4}
	inv := buildInventory(in)

	servers := rowFor(t, inv, ServersProject)
	if servers.Mode != SharedServers || servers.Status != StatusActive || !slices.Equal(servers.Users, []string{"data-feature-1"}) || servers.Next != "" {
		t.Fatalf("servers row %+v", servers)
	}
	row := rowFor(t, inv, "data-feature-1")
	if row.Mode != OwnData || row.Status != StatusAppStopped || row.Next != "cd /repo/feature && ods --own-data stack down" {
		t.Fatalf("own-data row %+v", row)
	}

	in.Containers, in.States = nil, nil
	inv = buildInventory(in)
	if servers := rowFor(t, inv, ServersProject); servers.Status != StatusStopped || servers.Next != "" {
		t.Fatalf("the volumes of the shared servers are listed for deletion: %+v", servers)
	}
}

func TestCleanupRowKeepsTheServersWhileAStackUsesThem(t *testing.T) {
	registry := t.TempDir()
	stack := newOwnDataStack(t, registry)
	fakeModelServerDown(t)
	mustUp(t, stack, serversProvider())

	compose := &fakeCompose{}
	row := StackRow{Project: ServersProject, Mode: SharedServers, Status: StatusOrphaned, Errors: []string{}}
	_, err := CleanupRow(context.Background(), stack.Registry, row, compose.down, ProjectOptions{LockWait: time.Second})
	if err == nil || !strings.Contains(err.Error(), stack.Project) || len(compose.projects) != 0 {
		t.Fatalf("cleanup stopped the servers that a stack uses: %v %v", err, compose.projects)
	}
}

func TestTargetOfAnOwnDataStackUsesTheServersAndItsData(t *testing.T) {
	stack := newOwnDataStack(t, t.TempDir())
	fakeModelServerDown(t)
	mustUp(t, stack, serversProvider())
	target, err := resolveOpenedTarget(stack, false)
	if err != nil {
		t.Fatal(err)
	}
	if target.ContainerProject() != ServersProject {
		t.Fatalf("container project = %s, want the servers", target.ContainerProject())
	}
	env, err := target.ServiceEnv()
	if err != nil {
		t.Fatal(err)
	}
	st, _ := stack.ReadState()
	for key, want := range ownDataEnv(stack.Project, st.RedisDB) {
		if got := EnvValue(env.With(), key); got != want {
			t.Errorf("target %s = %q, want %q", key, got, want)
		}
	}
}

func TestRestartRefusesWhileAnotherModeRunsWebInTheCheckout(t *testing.T) {
	isolated := newTestStack(t, t.TempDir())
	fakeModelServerDown(t)
	mustUp(t, isolated, &fakeProvider{services: []string{"web"}})
	ownData, err := Open(isolated.Root, "", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	if err := ownData.checkOtherStackWeb(); err == nil || !strings.Contains(err.Error(), string(Isolated)) {
		t.Fatalf("own-data restart beside a running isolated web server: %v", err)
	}
}

func TestOwnDataStackReusesAFreedRedisRangeAndLeavesOthersAlone(t *testing.T) {
	registry := t.TempDir()
	a := newOwnDataStack(t, registry)
	b := newOwnDataStack(t, registry)
	c := newOwnDataStack(t, registry)
	provider := serversProvider()
	fakeModelServerDown(t)

	mustUp(t, a, provider)
	mustUp(t, b, provider)
	if err := a.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	mustUp(t, c, provider)
	mustUp(t, b, provider)
	stB, _ := b.ReadState()
	stC, _ := c.ReadState()
	if stC.RedisDB != redisFirstDB || stB.RedisDB != redisFirstDB+redisDBsPerStack {
		t.Fatalf("Redis databases: b %d, c %d", stB.RedisDB, stC.RedisDB)
	}
	if !slices.Equal(provider.flushed, []string{"16", "19", "16"}) {
		t.Fatalf("emptied Redis databases = %v; the live stack's databases must never be emptied", provider.flushed)
	}
}

func TestOwnDataStackRefusesToStartWithoutTheServers(t *testing.T) {
	stack := newOwnDataStack(t, t.TempDir())
	provider := serversProvider()
	fakeModelServerDown(t)
	mustUp(t, stack, provider)
	if err := stack.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	st, _ := stack.ReadState()
	for name := range st.Ports {
		if isInfraLease(name) {
			t.Errorf("down kept the servers port %s", name)
		}
	}
	for name, run := range map[string]func(context.Context, Provider, Options) (*Status, error){"start": stack.Start, "restart": stack.Restart} {
		_, err := run(context.Background(), provider, testOptions())
		if err == nil || !strings.Contains(err.Error(), "ods --own-data stack up") {
			t.Errorf("%s after down: %v", name, err)
		}
	}
}

func TestFailedServersStartKeepsTheUserAndEmptiesRedisAgain(t *testing.T) {
	registry := t.TempDir()
	stack := newOwnDataStack(t, registry)
	provider := serversProvider()
	fakeModelServerDown(t)
	provider.prepareErr = errors.New("database not ready")
	if _, err := stack.Up(context.Background(), provider, testOptions()); err == nil {
		t.Fatal("up succeeded although the data could not be prepared")
	}
	st, _ := stack.ReadState()
	if st.Servers != ServersProject || st.RedisDB != 0 {
		t.Fatalf("a failed start does not keep the stack as a user without Redis databases: %+v", st)
	}
	if users, _ := stackUsers(stack.Registry, "", usesServers, true); len(users) != 1 {
		t.Fatalf("servers users after a failed start = %d", len(users))
	}
	provider.prepareErr = nil
	mustUp(t, stack, provider)
	if !slices.Equal(provider.flushed, []string{"16"}) {
		t.Fatalf("emptied Redis databases = %v after the retry", provider.flushed)
	}
}

func TestServersRedisAllocationFailsOnAnUnreadableUser(t *testing.T) {
	registry := t.TempDir()
	broken := newOwnDataStack(t, registry)
	fakeModelServerDown(t)
	mustUp(t, broken, serversProvider())
	path := filepath.Join(broken.StateDir, stateFileName)
	saved, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("{"), 0o644); err != nil {
		t.Fatal(err)
	}
	stack := newOwnDataStack(t, registry)
	_, upErr := stack.Up(context.Background(), serversProvider(), testOptions())
	// The cleanup stops the services that the saved state records.
	if err := os.WriteFile(path, saved, 0o644); err != nil {
		t.Fatal(err)
	}
	if upErr == nil || !strings.Contains(upErr.Error(), "stack record") {
		t.Fatalf("up with an unreadable servers user: %v", upErr)
	}
}

func TestPruneNeverDeletesTheServersVolumesAndReportsKeptData(t *testing.T) {
	registry := &Registry{Dir: t.TempDir()}
	compose := &fakeCompose{}
	opts := ProjectOptions{LockWait: time.Second, Volumes: true, Discover: DiscoverOptions{ListVolumes: func() (map[string]int, error) { return map[string]int{ServersProject: 3}, nil }}}
	servers := StackRow{Project: ServersProject, Mode: SharedServers, Status: StatusOrphaned, Errors: []string{}}
	result, err := CleanupRow(context.Background(), registry, servers, compose.down, opts)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{ServersProject}) || compose.volumes[0] || result.RemovedVolumes {
		t.Fatalf("prune of orphaned servers: downs %v, volumes %v, result %+v", compose.projects, compose.volumes, result)
	}

	orphan := StackRow{Project: "data-1234abcd-gone", Mode: OwnData, Status: StatusOrphaned, Errors: []string{}}
	result, err = CleanupRow(context.Background(), registry, orphan, compose.down, opts)
	if err != nil {
		t.Fatal(err)
	}
	if !result.KeptData || result.RemovedVolumes || len(compose.projects) != 1 {
		t.Fatalf("prune of an orphaned own-data stack: %+v, downs %v", result, compose.projects)
	}
}

func TestOwnDataDatabasesDifferInTheirFirstBytes(t *testing.T) {
	var databases []string
	for range 2 {
		parent := t.TempDir()
		dir := filepath.Join(parent, strings.Repeat("worktree", 6))
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
		gittest.Git(t, dir, "init", "-q")
		stack, err := Open(dir, "", OwnData)
		if err != nil {
			t.Fatal(err)
		}
		databases = append(databases, ownDataEnv(stack.Project, redisFirstDB)["POSTGRES_DB"])
	}
	if databases[0][:21] == databases[1][:21] {
		t.Fatalf("databases %v share their first 21 bytes, so shortened names collide", databases)
	}
}

func TestLeavingStackRemovesItsRecordWhileItHoldsTheServersLock(t *testing.T) {
	registry := t.TempDir()
	a := newOwnDataStack(t, registry)
	b := newOwnDataStack(t, registry)
	provider := serversProvider()
	compose := fakeModelServerDown(t)
	mustUp(t, a, provider)
	mustUp(t, b, provider)

	// Two stacks that leave together each see the other as a user unless
	// the record goes away before the lock is released.
	lock := &Stack{StateDir: sharedProjectDir(a.Registry, ServersProject)}
	st, err := a.ReadState()
	if err != nil {
		t.Fatal(err)
	}
	locked := false
	err = a.leaveShared(context.Background(), ServersProject, usesServers, compose.down, time.Second, func() error {
		release, err := lock.Lock(context.Background(), "test", 0)
		if err == nil {
			release()
		}
		locked = errors.Is(err, ErrLocked)
		st.Servers = ""
		return a.WriteState(st)
	})
	if err != nil {
		t.Fatal(err)
	}
	if !locked {
		t.Fatal("the stack removed its record after it released the servers lock")
	}
	stB, err := b.ReadState()
	if err != nil {
		t.Fatal(err)
	}
	if err := b.leaveServers(context.Background(), stB, compose.down, time.Second); err != nil {
		t.Fatal(err)
	}
	if !slices.Contains(compose.projects, ServersProject) {
		t.Fatalf("the last stack to leave kept the servers running: %v", compose.projects)
	}
}

func TestOwnDataProjectSwitchTakesEmptiedRedisDatabases(t *testing.T) {
	registry := t.TempDir()
	stack := newOwnDataStack(t, registry)
	provider := serversProvider()
	fakeModelServerDown(t)
	mustUp(t, stack, provider)
	if err := stack.Stop(context.Background(), testOptions()); err != nil {
		t.Fatal(err)
	}
	switched, err := Open(stack.Root, "data-other", OwnData)
	if err != nil {
		t.Fatal(err)
	}
	switched.Registry = stack.Registry
	mustUp(t, switched, provider)
	if !slices.Equal(provider.flushed, []string{"16", "16"}) {
		t.Fatalf("emptied Redis databases = %v; the new project must not get the old project's tasks", provider.flushed)
	}
}

func TestOwnDataProjectOfALongCheckoutNameIsValid(t *testing.T) {
	dir := filepath.Join(t.TempDir(), strings.Repeat("a", 39)+"-tail")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	gittest.Git(t, dir, "init", "-q")
	if _, err := Open(dir, "", OwnData); err != nil {
		t.Fatal(err)
	}
}

func TestStacksCannotTakeTheNameOfASharedProject(t *testing.T) {
	root := newTestStack(t, t.TempDir()).Root
	shared := []string{ServersProject, ModelServerProject("image")}
	for _, mode := range []Mode{Shared, Isolated, OwnData} {
		projects := shared
		if mode == OwnData {
			// Own-data mode turns '_' into '-'.
			projects = append(projects, "ods_servers", strings.ReplaceAll(shared[1], "-", "_"))
		}
		for _, project := range projects {
			if _, err := Open(root, project, mode); err == nil {
				t.Errorf("%s stack accepted the shared project %s", mode, project)
			}
		}
	}
}
