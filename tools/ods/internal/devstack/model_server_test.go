//go:build !windows

package devstack

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
)

// fakeRunningProjects replaces the Docker check with a set of projects whose
// containers run.
func fakeRunningProjects(t *testing.T, running map[string]bool) {
	t.Helper()
	original := projectContainersRunning
	projectContainersRunning = func(project string) (bool, error) { return running[project], nil }
	t.Cleanup(func() { projectContainersRunning = original })
}

// fakeModelServerDown records the shared model server projects that a stack
// lifecycle command stops.
func fakeModelServerDown(t *testing.T) *fakeCompose {
	t.Helper()
	compose := &fakeCompose{}
	original := ComposeDownProject
	ComposeDownProject = compose.down
	t.Cleanup(func() { ComposeDownProject = original })
	return compose
}

func TestModelServerProjectIsKeyedByImage(t *testing.T) {
	edge := ModelServerProject("onyxdotapp/onyx-model-server:edge")
	if edge != ModelServerProject("onyxdotapp/onyx-model-server:edge") {
		t.Fatal("one image named two model server projects")
	}
	if edge == ModelServerProject("onyxdotapp/onyx-model-server:v5.0.3") {
		t.Fatal("two images share one model server project")
	}
	if docker.NormalizeProjectName(edge) != edge || !strings.HasPrefix(edge, modelServerProjectPrefix) {
		t.Fatalf("model server project %q is not a valid Compose project name", edge)
	}
}

func TestIsolatedStacksShareOneModelServerUntilTheLastDown(t *testing.T) {
	registry := t.TempDir()
	a := newTestStack(t, registry)
	b := newTestStack(t, registry)
	const project = "ods-model-server-test"
	provider := &fakeProvider{services: []string{"api"}, modelServer: project}
	running := map[string]bool{a.Project: true, b.Project: true}
	fakeRunningProjects(t, running)
	compose := fakeModelServerDown(t)

	mustUp(t, a, provider)
	mustUp(t, b, provider)
	stA, _ := a.ReadState()
	stB, _ := b.ReadState()
	port := stA.Ports["MODEL_SERVER_HOST_PORT"]
	if stA.ModelServer != project || stB.ModelServer != project || port == 0 || stB.Ports["MODEL_SERVER_HOST_PORT"] != port {
		t.Fatalf("stacks do not share one model server: %+v %+v", stA, stB)
	}
	if want := []string{fmt.Sprintf("%s:%d", project, port)}; !slices.Equal(provider.modelServerUps, want) || provider.modelServerPulls != 1 {
		t.Fatalf("model server starts = %v and pulls = %d, want one start and pull for the first stack", provider.modelServerUps, provider.modelServerPulls)
	}
	env, fileEnv, err := b.serviceEnv(provider, stB.Ports, Options{})
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"MODEL_SERVER_PORT", "INDEXING_MODEL_SERVER_PORT"} {
		if got := EnvValue(env.With(fileEnv), name); got != fmt.Sprint(port) {
			t.Errorf("%s = %q, want the shared port %d", name, got, port)
		}
	}
	if status, err := b.Status(); err != nil || status.ModelServer != project {
		t.Fatalf("status does not name the shared model server: %+v %v", status, err)
	}

	running[a.Project] = false
	if err := a.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	if len(compose.projects) != 0 {
		t.Fatalf("down of one stack stopped the model server that another stack uses: %v", compose.projects)
	}
	if st, _ := a.ReadState(); st.ModelServer != "" {
		t.Fatalf("a stack that is down still records the model server: %+v", st)
	}
	if got := leaseNames(t, b.Registry, modelServerDir(b.Registry, project)); len(got) != 1 || got["MODEL_SERVER_HOST_PORT"] != port {
		t.Fatalf("model server leases while in use = %v", got)
	}

	running[b.Project] = false
	if err := b.Down(context.Background(), provider, testOptions()); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{project}) || compose.volumes[0] {
		t.Fatalf("down of the last user did not stop the model server: %v %v", compose.projects, compose.volumes)
	}
	if got := leaseNames(t, b.Registry, modelServerDir(b.Registry, project)); len(got) != 0 {
		t.Fatalf("model server leases after the last down = %v", got)
	}
}

func TestStackLeavesTheModelServerForALocalOneOrAnotherImage(t *testing.T) {
	stack := newTestStack(t, t.TempDir())
	provider := &fakeProvider{services: []string{"api"}, modelServer: "ods-model-server-edge"}
	fakeRunningProjects(t, map[string]bool{stack.Project: true})
	compose := fakeModelServerDown(t)
	mustUp(t, stack, provider)

	provider.modelServer = "ods-model-server-release"
	mustUp(t, stack, provider)
	st, _ := stack.ReadState()
	if st.ModelServer != "ods-model-server-release" || !slices.Equal(compose.projects, []string{"ods-model-server-edge"}) {
		t.Fatalf("image change did not move the stack to its own model server: %+v %v", st, compose.projects)
	}

	opts := testOptions()
	opts.LocalModelServer = true
	if status, err := stack.Up(context.Background(), provider, opts); err != nil || !status.Ready {
		t.Fatalf("up with a local model server: %v %+v", err, status)
	}
	st, _ = stack.ReadState()
	if _, ok := st.Ports["MODEL_SERVER_HOST_PORT"]; ok || st.ModelServer != "" {
		t.Fatalf("a local model server stack keeps the shared model server: %+v", st)
	}
	if !slices.Equal(compose.projects, []string{"ods-model-server-edge", "ods-model-server-release"}) {
		t.Fatalf("model server downs = %v", compose.projects)
	}
	if n := len(provider.modelServerUps); n != 2 || provider.modelServerPulls != 2 {
		t.Fatalf("a local model server stack started a shared model server: %v", provider.modelServerUps)
	}
}

func TestDownProjectOfTheLastUserStopsTheModelServer(t *testing.T) {
	const project = "ods-model-server-test"
	a, b := sharedPair(t)
	stack, err := Open(b.Root, "last-user", Isolated)
	if err != nil {
		t.Fatal(err)
	}
	stack.Registry = a.Registry
	running := map[string]bool{stack.Project: true}
	fakeRunningProjects(t, running)
	fakeModelServerDown(t)
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})

	compose := &fakeCompose{}
	opts := ProjectOptions{StopTimeout: testOptions().StopTimeout, LockWait: time.Second, Force: true, Discover: discoverWith(nil)}
	running[stack.Project] = false
	if _, err := DownProject(context.Background(), stack.Registry, stack.Project, compose.down, opts); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{stack.Project, project}) {
		t.Fatalf("compose down calls = %v, want the stack and then its model server", compose.projects)
	}
}

func TestDownProjectRefusesAModelServerInUseWithoutForce(t *testing.T) {
	const project = "ods-model-server-test"
	registry := t.TempDir()
	stack := newTestStack(t, registry)
	fakeRunningProjects(t, map[string]bool{stack.Project: true})
	fakeModelServerDown(t)
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})
	containers := append(onyxContainers(stack.Project, stack.Root, true, time.Now()),
		docker.ComposeContainer{Project: project, Service: "inference_model_server", State: "running"})

	compose := &fakeCompose{}
	opts := ProjectOptions{LockWait: time.Second, Discover: discoverWith(containers)}
	_, err := DownProject(context.Background(), stack.Registry, project, compose.down, opts)
	if err == nil || !strings.Contains(err.Error(), stack.Project) || len(compose.projects) != 0 {
		t.Fatalf("down --project stopped a model server in use: %v %v", err, compose.projects)
	}
	opts.Force = true
	result, err := DownProject(context.Background(), stack.Registry, project, compose.down, opts)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{project}) || result.ReleasedLeases != 1 {
		t.Fatalf("forced down of the model server: %v %+v", compose.projects, result)
	}
}

func TestInventoryShowsTheSharedModelServerAndItsUsers(t *testing.T) {
	const project = "ods-model-server-0123abcd"
	m := &fakeMachine{}
	m.worktree("/repo/a", "a")
	m.worktree("/repo/b", "b")
	user := isolatedState("/repo/.git", "a", "a-data", "/repo/a", PhaseReady)
	user.State.ModelServer = project
	down := isolatedState("/repo/.git", "b", "b-data", "/repo/b", PhaseStopped)
	down.State.ModelServer = project
	m.states = []stateRecord{user, down}
	m.containers = append(onyxContainers("a-data", "/repo/a", true, time.Now()), onyxContainers("b-data", "/repo/b", false, time.Now())...)
	m.containers = append(m.containers, docker.ComposeContainer{Project: project, Service: "inference_model_server", State: "running", WorkingDir: "/repo/a/deployment/docker_compose"})
	leaseRoot := "/data/stack/projects/" + ProjectName(project)
	m.leases = []Lease{{Root: leaseRoot, Name: "MODEL_SERVER_HOST_PORT", Port: 9000}}

	row := rowFor(t, buildInventory(m.input()), project)
	if row.Mode != SharedModelServer || row.Status != StatusActive || !slices.Equal(row.Users, []string{"a-data"}) || row.Next != "" {
		t.Fatalf("model server in use: %+v", row)
	}
	if row.LeaseRoot != leaseRoot || row.Leases["MODEL_SERVER_HOST_PORT"] != 9000 {
		t.Fatalf("model server lease is not on its row: %+v", row)
	}

	m.containers = onyxContainers("a-data", "/repo/a", false, time.Now())
	m.containers = append(m.containers, docker.ComposeContainer{Project: project, Service: "inference_model_server", State: "running"})
	row = rowFor(t, buildInventory(m.input()), project)
	if row.Status != StatusOrphaned || len(row.Users) != 0 || row.Next != "ods stack down --project "+project {
		t.Fatalf("unused model server: %+v", row)
	}
}

func TestUpDropsInfrastructureLeasesTheStackNoLongerRequests(t *testing.T) {
	stack := newTestStack(t, t.TempDir())
	if _, err := stack.Registry.LeaseFor(stack.leaseRoot(), stack.StateDir, []PortRequest{{Name: "MODEL_SERVER_HOST_PORT", Preferred: testBasePort + 600}}); err != nil {
		t.Fatal(err)
	}
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, infra: []PortRequest{{Name: "POSTGRES_HOST_PORT", Preferred: testBasePort + 700}}})
	got := leaseNames(t, stack.Registry, stack.leaseRoot())
	if _, ok := got["MODEL_SERVER_HOST_PORT"]; ok || got["POSTGRES_HOST_PORT"] == 0 {
		t.Fatalf("stack leases after up = %v, want POSTGRES_HOST_PORT only among infrastructure ports", got)
	}
	if st, _ := stack.ReadState(); st.Ports["MODEL_SERVER_HOST_PORT"] != 0 {
		t.Fatalf("state keeps a port the stack no longer leases: %v", st.Ports)
	}
}

func TestLeaveModelServerSkipsUnreadableStackRecords(t *testing.T) {
	const project = "ods-model-server-test"
	stack := newTestStack(t, t.TempDir())
	running := map[string]bool{stack.Project: true}
	fakeRunningProjects(t, running)
	compose := fakeModelServerDown(t)
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})
	broken := filepath.Join(stack.Registry.Dir, projectsDirName, "broken", ownerFileName)
	if err := os.MkdirAll(filepath.Dir(broken), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(broken, []byte("{not json"), 0o644); err != nil {
		t.Fatal(err)
	}

	running[stack.Project] = false
	if err := stack.Down(context.Background(), &fakeProvider{}, testOptions()); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{project}) {
		t.Fatalf("an unreadable owner record kept the model server: %v", compose.projects)
	}
}

func TestPruneOfTheLastOrphanedUserStopsTheModelServer(t *testing.T) {
	const project = "ods-model-server-test"
	a, b := sharedPair(t)
	stack, err := Open(b.Root, "orphan-user", Isolated)
	if err != nil {
		t.Fatal(err)
	}
	stack.Registry = a.Registry
	running := map[string]bool{stack.Project: true}
	fakeRunningProjects(t, running)
	fakeModelServerDown(t)
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})
	containers := onyxContainers(stack.Project, stack.Root, true, time.Now())
	if err := os.RemoveAll(stack.Root); err != nil {
		t.Fatal(err)
	}
	row := rowFor(t, Discover(stack.Registry, discoverWith(containers)), stack.Project)
	if row.Status != StatusOrphaned {
		t.Fatalf("removed worktree is not an orphan: %+v", row)
	}

	compose := &fakeCompose{}
	running[stack.Project] = false
	opts := ProjectOptions{StopTimeout: testOptions().StopTimeout, LockWait: time.Second, Discover: discoverWith(containers)}
	if _, err := CleanupRow(context.Background(), stack.Registry, row, compose.down, opts); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{stack.Project, project}) {
		t.Fatalf("prune compose down calls = %v, want the orphan and then its model server", compose.projects)
	}
}

func TestRecreatedModelServerKeepsThePortOtherStacksUse(t *testing.T) {
	const project = "ods-model-server-test"
	registry := t.TempDir()
	a := newTestStack(t, registry)
	b := newTestStack(t, registry)
	fakeRunningProjects(t, map[string]bool{a.Project: true, b.Project: true})
	fakeModelServerDown(t)
	busy, err := net.Listen("tcp", fmt.Sprintf(":%d", testBasePort+500))
	if err != nil {
		t.Fatal(err)
	}
	provider := &fakeProvider{services: []string{"api"}, modelServer: project}
	mustUp(t, a, provider)
	stA, _ := a.ReadState()
	port := stA.Ports["MODEL_SERVER_HOST_PORT"]
	if port == testBasePort+500 {
		t.Fatal("the shared model server took a busy port")
	}
	_ = busy.Close()
	delete(provider.modelServerPorts, project)

	mustUp(t, b, provider)
	if got := provider.modelServerUps[len(provider.modelServerUps)-1]; got != fmt.Sprintf("%s:%d", project, port) {
		t.Fatalf("recreated model server = %s, want the port %d that the other stack records", got, port)
	}
}

func TestUnhealthyModelServerIsRecreatedOnItsPort(t *testing.T) {
	const project = "ods-model-server-test"
	registry := t.TempDir()
	a := newTestStack(t, registry)
	b := newTestStack(t, registry)
	fakeRunningProjects(t, map[string]bool{a.Project: true, b.Project: true})
	fakeModelServerDown(t)
	provider := &fakeProvider{services: []string{"api"}, modelServer: project}
	mustUp(t, a, provider)
	provider.modelServerUnhealthy = true
	mustUp(t, b, provider)
	if len(provider.modelServerUps) != 2 || provider.modelServerUps[0] != provider.modelServerUps[1] {
		t.Fatalf("model server starts = %v, want a second start on the same port", provider.modelServerUps)
	}
}

func TestFailedModelServerStopKeepsTheRecordForARetry(t *testing.T) {
	const project = "ods-model-server-test"
	stack := newTestStack(t, t.TempDir())
	running := map[string]bool{stack.Project: true}
	fakeRunningProjects(t, running)
	compose := fakeModelServerDown(t)
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})
	running[stack.Project] = false

	ComposeDownProject = func(context.Context, string, bool) error { return errors.New("docker failed") }
	if err := stack.Down(context.Background(), &fakeProvider{}, testOptions()); err == nil {
		t.Fatal("down hid the failed model server stop")
	}
	if st, _ := stack.ReadState(); st.ModelServer != project {
		t.Fatalf("a failed stop dropped the model server record: %+v", st)
	}
	ComposeDownProject = compose.down
	if err := stack.Down(context.Background(), &fakeProvider{}, testOptions()); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{project}) {
		t.Fatalf("retry did not stop the model server: %v", compose.projects)
	}
}

func TestCleanupRowReadsModelServerUsersAgainUnderTheLock(t *testing.T) {
	const project = "ods-model-server-test"
	stack := newTestStack(t, t.TempDir())
	fakeRunningProjects(t, map[string]bool{stack.Project: true})
	fakeModelServerDown(t)
	// The row was listed before the stack started to use the server.
	row := StackRow{Project: project, Mode: SharedModelServer, Status: StatusOrphaned, Errors: []string{}}
	mustUp(t, stack, &fakeProvider{services: []string{"api"}, modelServer: project})

	compose := &fakeCompose{}
	_, err := CleanupRow(context.Background(), stack.Registry, row, compose.down, ProjectOptions{LockWait: time.Second})
	if err == nil || !strings.Contains(err.Error(), stack.Project) || len(compose.projects) != 0 {
		t.Fatalf("cleanup of an old listing stopped a model server in use: %v %v", err, compose.projects)
	}
}

func TestStoppedModelServerInUseKeepsItsPortWhenTheLeaseIsBusy(t *testing.T) {
	const project = "ods-model-server-test"
	registry := t.TempDir()
	a := newTestStack(t, registry)
	b := newTestStack(t, registry)
	fakeRunningProjects(t, map[string]bool{a.Project: true, b.Project: true})
	fakeModelServerDown(t)
	provider := &fakeProvider{services: []string{"api"}, modelServer: project}
	mustUp(t, a, provider)
	stA, _ := a.ReadState()
	port := stA.Ports["MODEL_SERVER_HOST_PORT"]
	delete(provider.modelServerPorts, project)
	busy, err := net.Listen("tcp", fmt.Sprintf(":%d", port))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = busy.Close() }()

	mustUp(t, b, provider)
	if got := provider.modelServerUps[len(provider.modelServerUps)-1]; got != fmt.Sprintf("%s:%d", project, port) {
		t.Fatalf("restarted model server = %s, want its port %d while another stack uses it", got, port)
	}
}

func TestStoppedModelServerWithoutUsersMayMoveItsPort(t *testing.T) {
	const project = "ods-model-server-test"
	registry := t.TempDir()
	a := newTestStack(t, registry)
	running := map[string]bool{a.Project: true}
	fakeRunningProjects(t, running)
	fakeModelServerDown(t)
	provider := &fakeProvider{services: []string{"api"}, modelServer: project}
	mustUp(t, a, provider)
	stA, _ := a.ReadState()
	port := stA.Ports["MODEL_SERVER_HOST_PORT"]
	delete(provider.modelServerPorts, project)
	busy, err := net.Listen("tcp", fmt.Sprintf(":%d", port))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = busy.Close() }()

	mustUp(t, a, provider)
	if st, _ := a.ReadState(); st.Ports["MODEL_SERVER_HOST_PORT"] == port {
		t.Fatalf("a server with no other user stayed on its busy port %d", port)
	}
}

func TestModelServerVolumesLeftByTheLastDownAreListedAndPrunable(t *testing.T) {
	const project = "ods-model-server-0123abcd"
	m := &fakeMachine{}
	in := m.input()
	in.Volumes = map[string]int{project: 2, "unrelated": 1}
	row := rowFor(t, buildInventory(in), project)
	if row.Mode != SharedModelServer || row.Status != StatusOrphaned || row.Volumes != 2 || row.Next != "ods stack prune --volumes" {
		t.Fatalf("model server volumes: %+v", row)
	}

	registry := &Registry{Dir: t.TempDir()}
	listed := map[string]int{project: 2}
	opts := ProjectOptions{LockWait: time.Second, Volumes: true, Discover: DiscoverOptions{
		ListContainers: func() ([]docker.ComposeContainer, error) { return nil, nil },
		ListVolumes:    func() (map[string]int, error) { return listed, nil },
	}}
	row = rowFor(t, Discover(registry, opts.Discover), project)
	compose := &fakeCompose{}
	listed = map[string]int{}
	result, err := CleanupRow(context.Background(), registry, row, compose.down, opts)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(compose.projects, []string{project}) || !compose.volumes[0] || !result.RemovedVolumes {
		t.Fatalf("prune --volumes did not delete the model server volumes: %v %v %+v", compose.projects, compose.volumes, result)
	}
}
