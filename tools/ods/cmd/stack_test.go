//go:build !windows

package cmd

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
)

func stackTestRepo(t *testing.T) (root string, calls map[string]string) {
	t.Helper()
	binDir := devtoolBinDir(t)
	ps, err := exec.LookPath("/bin/ps")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(ps, filepath.Join(binDir, "ps")); err != nil {
		t.Fatal(err)
	}
	root = devtoolRepo(t)
	t.Setenv("XDG_DATA_HOME", t.TempDir())
	for _, dir := range []string{".vscode", "backend", "web", filepath.Join("web", "node_modules"), filepath.Join("deployment", "docker_compose"), filepath.Join(".venv", "bin")} {
		if err := os.MkdirAll(filepath.Join(root, dir), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	writeFile(t, filepath.Join(root, ".vscode", "env_template.txt"), "GEN_AI_API_KEY=<REPLACE THIS>\n")
	writeFile(t, filepath.Join(root, ".vscode", "env.web_template.txt"), "AUTH_TYPE=basic\n")
	writeFile(t, filepath.Join(root, ".vscode", ".env"), "S3_LEGACY_ENDPOINT_URL=http://localhost:9005\nKEEP=1\n")
	writeFile(t, filepath.Join(root, "web", "node_modules", "keep"), "")
	writeFile(t, filepath.Join(root, "web", "bun.lock"), "{}")

	calls = map[string]string{}
	// docker port answers for the relational_db container only.
	calls["docker"] = devtoolFakeTool(t, binDir, "docker", `
if [ "$1" = port ]; then
  case "$2" in *relational_db*) echo "0.0.0.0:5555"; exit 0;; *) exit 1;; esac
fi
if [ "$1" = ps ]; then echo owned-inference-container; fi
exit 0
`)
	for _, tool := range []string{"uv", "bun", "tail"} {
		calls[tool] = devtoolFakeTool(t, binDir, tool, "exit 0\n")
	}
	alembic := filepath.Join(root, ".venv", "bin", "alembic")
	writeFile(t, alembic, "#!/bin/sh\nprintf '%s\\0' \"$#\" \"$@\" >> \"$0.calls\"\nprintf 'HOST=%s PORT=%s\\n' \"$POSTGRES_HOST\" \"$POSTGRES_PORT\" > \"$0.env\"\n")
	if err := os.Chmod(alembic, 0o755); err != nil {
		t.Fatal(err)
	}
	calls["alembic"] = alembic + ".env"
	python := devstack.PythonExecutable(root)
	writeFile(t, python, "#!/bin/sh\nexit 10\n")
	if err := os.Chmod(python, 0o755); err != nil {
		t.Fatal(err)
	}
	return root, calls
}

func TestStackProvider_infraPortsAndEnv(t *testing.T) {
	root, _ := stackTestRepo(t)
	stack, provider := openStack(nil)
	if stack.Root != root || stack.Project != devstack.ProjectName(root) {
		t.Fatalf("stack %+v", stack)
	}

	reqs, err := provider.InfraPorts()
	if err != nil {
		t.Fatal(err)
	}
	byName := map[string]devstack.PortRequest{}
	for _, r := range reqs {
		byName[r.Name] = r
	}
	if pg := byName["POSTGRES_HOST_PORT"]; pg.Fixed != 5555 || pg.Preferred != 5432 {
		t.Errorf("postgres request %+v", pg)
	}
	if redis := byName["REDIS_HOST_PORT"]; redis.Fixed != 0 || redis.Preferred != 6379 {
		t.Errorf("redis request %+v", redis)
	}
	if model, ok := byName["MODEL_SERVER_HOST_PORT"]; ok {
		t.Errorf("a stack leases its own model server port: %+v", model)
	}

	env := provider.InfraEnv(map[string]int{"POSTGRES_HOST_PORT": 5555, "OBJECT_STORE_HOST_PORT": 9010, "MODEL_SERVER_HOST_PORT": 9001, "web": 3000})
	want := map[string]string{"POSTGRES_PORT": "5555", "S3_ENDPOINT_URL": "http://localhost:9010", "MODEL_SERVER_PORT": "9001"}
	if !reflect.DeepEqual(env, want) {
		t.Errorf("InfraEnv = %v, want %v", env, want)
	}

	app := provider.AppPorts(devstack.Options{Profile: devstack.ProfileFull, LocalModelServer: true})
	var names []string
	for _, r := range app {
		names = append(names, r.Name)
	}
	if !reflect.DeepEqual(names, []string{"web", "api", "mcp", "model", "celery-primary-metrics", "celery-light-metrics", "celery-docfetching-metrics", "celery-docconversion-metrics", "celery-docprocessing-metrics", "celery-heavy-metrics", "celery-scheduled_tasks-metrics"}) {
		t.Errorf("app ports %v", names)
	}
}

func TestStackProvider_composeUpWritesPortsAndRemovesStackModelServers(t *testing.T) {
	root, calls := stackTestRepo(t)
	stack, provider := openStack(nil)

	ports := map[string]int{"POSTGRES_HOST_PORT": 5555, "REDIS_HOST_PORT": 6380, "web": 3000}
	if err := provider.ComposeUp(context.Background(), ports, devstack.Options{}); err != nil {
		t.Fatal(err)
	}
	composeEnv := devtoolReadFile(t, filepath.Join(root, "deployment", "docker_compose", ".env"))
	for _, want := range []string{"POSTGRES_HOST_PORT=5555\n", "REDIS_HOST_PORT=6380\n", "MINIO_REPLICAS=0\n"} {
		if !strings.Contains(composeEnv, want) {
			t.Errorf("compose .env lacks %q:\n%s", want, composeEnv)
		}
	}
	var up, remove []string
	for _, c := range devtoolCalls(t, calls["docker"]) {
		if len(c.Args) > 1 && c.Args[0] == "compose" && slices.Contains(c.Args, "up") {
			up = c.Args
		}
		if len(c.Args) > 1 && c.Args[0] == "compose" && slices.Contains(c.Args, "rm") && up == nil {
			remove = c.Args
		}
		if slices.Contains(c.Args, "pull") {
			t.Errorf("stack compose up pulled a model server image: %v", c.Args)
		}
	}
	if up == nil {
		t.Fatal("docker compose up was not run")
	}
	for _, want := range []string{"-p", stack.Project, "--stop", "--force", "inference_model_server", "indexing_model_server"} {
		if !slices.Contains(remove, want) {
			t.Errorf("compose rm of the stack's model servers before up lacks %q: %v", want, remove)
		}
	}
	for _, want := range []string{"-p", stack.Project, "--wait", "relational_db", "cache"} {
		if !slices.Contains(up, want) {
			t.Errorf("compose up args lack %q: %v", want, up)
		}
	}
	if slices.Contains(up, "inference_model_server") || slices.Contains(up, "indexing_model_server") {
		t.Errorf("compose up started model servers in the stack's own project: %v", up)
	}
	env := devtoolReadFile(t, filepath.Join(root, ".vscode", ".env"))
	if strings.Contains(env, "S3_LEGACY_ENDPOINT_URL") || !strings.Contains(env, "KEEP=1") {
		t.Errorf(".vscode/.env after compose up:\n%s", env)
	}

	if err := provider.ComposeDown(context.Background()); err != nil {
		t.Fatal(err)
	}
	last := devtoolCalls(t, calls["docker"])
	if args := last[len(last)-1].Args; !slices.Contains(args, "down") {
		t.Errorf("compose down args %v", args)
	}
}

func TestStackProvider_prepareAndMigrate(t *testing.T) {
	_, calls := stackTestRepo(t)
	_, provider := openStack(nil)

	if err := provider.Prepare(context.Background()); err != nil {
		t.Fatal(err)
	}
	if uv := devtoolCalls(t, calls["uv"]); len(uv) != 1 || !reflect.DeepEqual(uv[0].Args, []string{"sync", "--frozen"}) {
		t.Errorf("uv calls %v", uv)
	}
	if docker := devtoolCalls(t, calls["docker"]); len(docker) == 0 || docker[0].Args[0] != "info" {
		t.Errorf("docker calls %v", docker)
	}

	env := []string{"POSTGRES_HOST=localhost", "POSTGRES_PORT=5555"}
	if err := provider.Migrate(context.Background(), env); err != nil {
		t.Fatal(err)
	}
	if got := devtoolReadFile(t, calls["alembic"]); got != "HOST=localhost PORT=5555\n" {
		t.Errorf("alembic env %q", got)
	}
}

func TestStackProvider_prepareReportsMissingTool(t *testing.T) {
	root, _ := stackTestRepo(t)
	_, provider := openStack(nil)
	if err := os.Remove(filepath.Join(filepath.Dir(os.Getenv("PATH")), filepath.Base(os.Getenv("PATH")), "bun")); err != nil {
		t.Fatal(err)
	}
	err := provider.Prepare(context.Background())
	if err == nil || !strings.Contains(err.Error(), "bun is not installed") {
		t.Errorf("Prepare in %s: %v", root, err)
	}
}

func TestStackPlanCommand_printsResolvedServices(t *testing.T) {
	root, _ := stackTestRepo(t)
	writeFile(t, filepath.Join(root, ".vscode", "launch.json"), `{
  "compounds": [{"name": "Run All Onyx Services", "configurations": ["Web Server", "API Server", "Celery primary"]}],
  "configurations": [
    {"name": "Web Server", "type": "node", "request": "launch", "cwd": "${workspaceRoot}/web", "runtimeExecutable": "bun", "runtimeArgs": ["run", "dev"]},
    {"name": "API Server", "type": "debugpy", "request": "launch", "module": "uvicorn", "cwd": "${workspaceFolder}/backend", "args": ["onyx.main:app", "--port", "8080"]},
    {"name": "Celery primary", "type": "debugpy", "request": "launch", "program": "${workspaceFolder}/backend/scripts/dev_celery_reload.py", "cwd": "${workspaceFolder}/backend", "args": ["-A", "primary"]}
  ]
}`)
	cmd := NewRootCommand()
	cmd.SetArgs([]string{"stack", "plan", "--profile", "minimal"})
	out := composeCapture(t, &os.Stdout, func() {
		if err := cmd.Execute(); err != nil {
			t.Error(err)
		}
	})
	python := devstack.PythonExecutable(root)
	want := "web (Web Server): cd " + filepath.Join(root, "web") + " && bun run dev\n" +
		"api (API Server): cd " + filepath.Join(root, "backend") + " && " + python + " -m uvicorn onyx.main:app --port 8080\n"
	if out != want {
		t.Errorf("plan output:\n%s\nwant:\n%s", out, want)
	}
}

func TestPrintStackStatus(t *testing.T) {
	healthy := true
	status := &devstack.Status{
		Project: "onyx-abc", Profile: "default", Phase: devstack.PhaseReady, Ready: true,
		Ports: map[string]int{"web": 3000, "api": 8080},
		URLs:  map[string]string{"web": "http://localhost:3000", "api": "http://localhost:8080"},
		Services: []devstack.ServiceStatus{
			{Name: "Web Server", Slug: "web", State: devstack.StateRunning, PID: 12, Healthy: &healthy},
			{Name: "Slack Bot", Slug: "slack-bot", State: devstack.StateSkipped, Reason: "port 8000 busy"},
		},
		Errors: []string{"boom"},
	}
	text := composeCapture(t, &os.Stdout, func() { printStackStatus(status, false) })
	for _, want := range []string{"project: onyx-abc", "ready:   true", "api:     http://localhost:8080", "running  web", "healthy", "skipped  slack-bot", "port 8000 busy", "error:   boom"} {
		if !strings.Contains(text, want) {
			t.Errorf("text status lacks %q:\n%s", want, text)
		}
	}
	js := composeCapture(t, &os.Stdout, func() { printStackStatus(status, true) })
	if !strings.Contains(js, `"phase": "ready"`) || !strings.Contains(js, `"healthy": true`) {
		t.Errorf("json status:\n%s", js)
	}
}

func TestRunStackLogs(t *testing.T) {
	root, calls := stackTestRepo(t)
	stack, _ := openStack(nil)
	if err := runStackLogs(stack, nil, 10, false); err == nil || !strings.Contains(err.Error(), "no dev stack") {
		t.Errorf("logs without state: %v", err)
	}
	webLog := filepath.Join(root, "web.log")
	apiLog := filepath.Join(root, "api.log")
	st := &devstack.State{Phase: devstack.PhaseReady, Services: []devstack.ServiceRecord{
		{Name: "Web Server", Slug: "web", Log: webLog, StartedAt: time.Now()},
		{Name: "API Server", Slug: "api", Log: apiLog, StartedAt: time.Now()},
		{Name: "Slack Bot", Slug: "slack-bot", Skipped: "busy"},
	}}
	if err := stack.WriteState(st); err != nil {
		t.Fatal(err)
	}

	if err := runStackLogs(stack, nil, 10, false); err != nil {
		t.Fatal(err)
	}
	if err := runStackLogs(stack, []string{"api"}, 5, true); err != nil {
		t.Fatal(err)
	}
	if err := runStackLogs(stack, []string{"nope"}, 5, false); err == nil || !strings.Contains(err.Error(), "no logs for nope") {
		t.Errorf("unknown service: %v", err)
	}
	tail := devtoolCalls(t, calls["tail"])
	if len(tail) != 2 {
		t.Fatalf("tail calls %v", tail)
	}
	if !reflect.DeepEqual(tail[0].Args, []string{"-n", "10", webLog, apiLog}) {
		t.Errorf("all logs: %v", tail[0].Args)
	}
	if !reflect.DeepEqual(tail[1].Args, []string{"-n", "5", "-F", apiLog}) {
		t.Errorf("one log followed: %v", tail[1].Args)
	}
}

func runStackCommand(t *testing.T, args ...string) string {
	t.Helper()
	cmd := NewRootCommand()
	cmd.SetArgs(append([]string{"stack"}, args...))
	return composeCapture(t, &os.Stdout, func() {
		if err := cmd.Execute(); err != nil {
			t.Error(err)
		}
	})
}

func TestStackCommands_lifecycleWithFakeService(t *testing.T) {
	root, _ := stackTestRepo(t)
	// The only service is a worker with no port, run by a fake interpreter
	// that just stays alive.
	writeFile(t, filepath.Join(root, ".venv", "bin", "python"), "#!/bin/sh\nif [ \"$1\" = -c ]; then exit 10; fi\nexec /bin/sleep 300\n")
	if err := os.Chmod(filepath.Join(root, ".venv", "bin", "python"), 0o755); err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(root, ".vscode", "launch.json"), `{
  "compounds": [{"name": "Run All Onyx Services", "configurations": ["Celery primary"]}],
  "configurations": [
    {"name": "Celery primary", "type": "debugpy", "request": "launch", "program": "${workspaceFolder}/backend/scripts/dev_celery_reload.py", "cwd": "${workspaceFolder}/backend", "args": ["-A", "primary"]}
  ]
}`)
	stack, _ := openStack(nil)
	t.Cleanup(func() {
		_ = stack.Stop(context.Background(), devstack.Options{StopTimeout: 2 * time.Second, LockWait: 10 * time.Second})
	})

	runStackCommand(t, "stop")
	runStackCommand(t, "down")

	out := runStackCommand(t, "up", "--profile", "full", "--skip-prepare", "--timeout", "20s", "--json")
	if !strings.Contains(out, `"phase": "ready"`) || !strings.Contains(out, `"slug": "celery-primary"`) {
		t.Fatalf("up output:\n%s", out)
	}
	if !strings.Contains(devtoolReadFile(t, filepath.Join(root, ".vscode", ".env")), "POSTGRES_PORT=5555") {
		t.Error("infra port was not written to .vscode/.env")
	}
	out = runStackCommand(t, "status")
	if !strings.Contains(out, "ready:   true") || !strings.Contains(out, "running  celery-primary") {
		t.Errorf("status output:\n%s", out)
	}
	runStackCommand(t, "logs", "celery-primary")
	out = runStackCommand(t, "restart", "--profile", "full", "--skip-prepare", "--timeout", "20s")
	if !strings.Contains(out, "phase:   ready") {
		t.Errorf("restart output:\n%s", out)
	}
	runStackCommand(t, "stop")
	st, err := stack.ReadState()
	if err != nil || st == nil || st.Phase != devstack.PhaseStopped || len(st.Services) != 0 {
		t.Errorf("state after stop: %+v %v", st, err)
	}
	runStackCommand(t, "down")
}

func TestStackProvider_modelServerUpRecreatesAfterAFailedHealthWait(t *testing.T) {
	for _, tc := range []struct {
		name       string
		recreateOK bool
	}{
		{"recreate succeeds", true},
		{"recreate fails", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, calls := stackTestRepo(t)
			recreate := "exit 0"
			if !tc.recreateOK {
				recreate = "exit 1"
			}
			devtoolFakeTool(t, filepath.Dir(calls["docker"]), "docker", `
for arg in "$@"; do
  case "$arg" in --no-recreate) exit 1;; --force-recreate) `+recreate+`;; esac
done
exit 0
`)
			_, provider := openStack(nil)
			err := provider.ModelServerUp(context.Background(), "ods-model-server-test", 9003, true)
			if tc.recreateOK != (err == nil) {
				t.Fatalf("ModelServerUp error = %v, want an error only when the recreate fails", err)
			}
			got := devtoolCalls(t, calls["docker"])
			if len(got) != 2 || !slices.Contains(got[0].Args, "--no-recreate") || !slices.Contains(got[1].Args, "--force-recreate") || !slices.Contains(got[1].Args, "ods-model-server-test") {
				t.Fatalf("docker calls = %v, want a health wait and then a recreate of the same project", got)
			}
		})
	}
}

func TestModelServerImage(t *testing.T) {
	for _, tc := range []struct {
		env  map[string]string
		want string
	}{
		{nil, devModelServerImage},
		{map[string]string{"IMAGE_TAG": "v5.0.3"}, "onyxdotapp/onyx-model-server:v5.0.3"},
		{map[string]string{"IMAGE_TAG": "v5.0.3", "ONYX_MODEL_SERVER_IMAGE": "registry.local/model:dev"}, "registry.local/model:dev"},
	} {
		if got := modelServerImage(func(key string) string { return tc.env[key] }); got != tc.want {
			t.Errorf("image with %v = %q, want %q", tc.env, got, tc.want)
		}
	}
}

func TestStackProvider_modelServerPullAndRecreate(t *testing.T) {
	for _, tc := range []struct {
		name  string
		image string
		pull  bool
	}{
		{"dev image", "", true},
		{"chosen image", "registry.local/model:dev", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("IMAGE_TAG", "")
			t.Setenv("ONYX_MODEL_SERVER_IMAGE", tc.image)
			_, calls := stackTestRepo(t)
			_, provider := openStack(nil)
			project, req, healthy := provider.ModelServer()
			if project != devstack.ModelServerProject(modelServerImage(os.Getenv)) || req.Name != "MODEL_SERVER_HOST_PORT" || req.Preferred != 9000 || req.Fixed != 0 || healthy {
				t.Fatalf("model server %s request %+v", project, req)
			}
			if err := provider.PullModelServer(context.Background()); err != nil {
				t.Fatal(err)
			}
			if err := provider.ModelServerUp(context.Background(), project, 9003, false); err != nil {
				t.Fatal(err)
			}
			var up []string
			pulled := false
			for _, c := range devtoolCalls(t, calls["docker"]) {
				if slices.Contains(c.Args, "pull") {
					pulled = slices.Contains(c.Args, project)
				}
				if slices.Contains(c.Args, "up") {
					up = c.Args
				}
			}
			if pulled != tc.pull {
				t.Errorf("pulled = %t, want %t", pulled, tc.pull)
			}
			// A stopped container keeps its old port binding unless it is recreated.
			for _, want := range []string{"-p", project, "--wait", "--force-recreate", "inference_model_server"} {
				if !slices.Contains(up, want) {
					t.Errorf("model server up lacks %q: %v", want, up)
				}
			}
			if slices.Contains(up, "indexing_model_server") {
				t.Errorf("model server up started the indexing server: %v", up)
			}

			// A running server that becomes healthy in the wait is kept.
			before := len(devtoolCalls(t, calls["docker"]))
			if err := provider.ModelServerUp(context.Background(), project, 9003, true); err != nil {
				t.Fatal(err)
			}
			waits := devtoolCalls(t, calls["docker"])[before:]
			if len(waits) != 1 || !slices.Contains(waits[0].Args, "--no-recreate") || !slices.Contains(waits[0].Args, "--wait") {
				t.Errorf("running server calls = %v, want one health wait without a recreate", waits)
			}
		})
	}
}

func TestProjectInCheckoutMatchesTheRecordedProject(t *testing.T) {
	_, _ = stackTestRepo(t)
	stack, _ := openStack(nil)
	if projectInCheckout(stack.Project) {
		t.Fatal("a checkout without state matched the project")
	}
	if err := stack.WriteState(&devstack.State{Phase: devstack.PhaseStopped}); err != nil {
		t.Fatal(err)
	}
	if !projectInCheckout(stack.Project) || projectInCheckout("another-project") {
		t.Fatal("project selection does not follow the checkout's state")
	}
}
