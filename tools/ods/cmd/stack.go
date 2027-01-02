package cmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/alembic"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/dotenv"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/postgres"
)

// exitHook ends the process with a code after the status was printed. It
// goes through logrus so its exit handlers run; tests replace it.
var exitHook = func(code int) { log.StandardLogger().Exit(code) }

type stackOptions struct {
	devstack.Options
	JSON bool
}

// NewStackCommand creates the "stack" command that runs the local dev stack
// of the current worktree.
func NewStackCommand() *cobra.Command {
	cmd := &cobra.Command{
		Use:   "stack",
		Short: "Run the local dev stack of this worktree",
		Long: `Run the local Onyx dev stack of a source checkout: Compose infrastructure,
migrations, and the application services from .vscode/launch.json.

Start with "ods stack status" for this worktree, or "ods stack ls" for every
stack on this machine. Each command prints the next command to run.
Worktrees share infrastructure and data by default. Add --own-data to run this
worktree beside others with its own data on shared servers, or --isolated for
its own containers.
See tools/ods/README.md for profiles, ports and ownership.`,
		Example: `  ods stack status
  ods stack ls
  ods stack up --profile minimal
  ods stack down --project NAME`,
	}
	for _, group := range []struct{ id, title string }{{"find", "Find stacks:"}, {"run", "Run this worktree's stack:"}, {"clean", "Clean up:"}} {
		cmd.AddGroup(&cobra.Group{ID: group.id, Title: group.title})
	}

	cmd.AddCommand(newStackLifecycleCommand("up", "Set up the worktree, start infrastructure, migrate and start the services"))
	cmd.AddCommand(newStackLifecycleCommand("start", "Start or reconcile the services against running infrastructure"))
	cmd.AddCommand(newStackLifecycleCommand("restart", "Stop the services, clear the Next.js development cache, and start the services again"))
	cmd.AddCommand(newStackStopCommand("stop", "Stop the services, keep the infrastructure"))
	cmd.AddCommand(newStackStopCommand("down", "Stop the services and the infrastructure (volumes are kept)"))
	cmd.AddCommand(newStackStatusCommand())
	cmd.AddCommand(newStackLsCommand())
	cmd.AddCommand(newStackPruneCommand())
	cmd.AddCommand(newStackLogsCommand())
	cmd.AddCommand(newStackPlanCommand())
	groups := map[string]string{
		"status": "find", "ls": "find", "logs": "find", "plan": "find",
		"up": "run", "start": "run", "restart": "run", "stop": "run", "down": "run",
		"prune": "clean",
	}
	for _, child := range cmd.Commands() {
		child.GroupID = groups[child.Name()]
	}
	cmd.SetHelpCommandGroupID("find")
	cmd.SetCompletionCommandGroupID("find")
	return cmd
}

func addStackPlanFlags(cmd *cobra.Command, opts *stackOptions) {
	cmd.Flags().StringVar(&opts.Profile, "profile", devstack.ProfileDefault, "Services to run: "+strings.Join(devstack.Profiles, ", "))
	cmd.Flags().BoolVar(&opts.LocalModelServer, "local-model-server", false, "Run the model server from the checkout instead of the shared model server")
}

func newStackLifecycleCommand(name, short string) *cobra.Command {
	opts := &stackOptions{}
	cmd := &cobra.Command{
		Use:   name,
		Short: short,
		Args:  cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			stack, provider := openStack(cmd)
			ctx := context.Background()
			var status *devstack.Status
			var err error
			switch name {
			case "up":
				status, err = stack.Up(ctx, provider, opts.Options)
			case "start":
				status, err = stack.Start(ctx, provider, opts.Options)
			default:
				status, err = stack.Restart(ctx, provider, opts.Options)
			}
			if err != nil && status == nil {
				// Setup failed before the services were reached; report the
				// recorded phase and errors so the caller still gets a status.
				if recorded, serr := stack.Status(); serr == nil && recorded != nil {
					status = recorded
				}
			}
			if status != nil {
				printStackStatus(status, opts.JSON)
			}
			if err != nil {
				log.Error(err)
				switch {
				case errors.Is(err, devstack.ErrLocked):
					exitHook(3)
				case status != nil && status.Phase != devstack.PhaseFailed:
					exitHook(2)
				default:
					exitHook(1)
				}
			}
		},
	}
	addStackPlanFlags(cmd, opts)
	cmd.Flags().DurationVar(&opts.ReadyTimeout, "timeout", 3*time.Minute, "How long to wait for the services to become healthy")
	cmd.Flags().DurationVar(&opts.LockWait, "lock-wait", 10*time.Minute, "How long to wait for another lifecycle command on this worktree")
	cmd.Flags().DurationVar(&opts.StopTimeout, "stop-timeout", 20*time.Second, "Grace period before a stale service is killed")
	cmd.Flags().BoolVar(&opts.SkipPrepare, "skip-prepare", false, "Skip uv sync and bun install")
	cmd.Flags().BoolVar(&opts.JSON, "json", false, "Print the status as JSON")
	return cmd
}

func newStackStopCommand(name, short string) *cobra.Command {
	opts := &stackOptions{}
	var force bool
	cmd := &cobra.Command{
		Use:   name,
		Short: short,
		Long: short + `.

With --project NAME, the command resolves the project from its owner record,
its saved state, or its Docker labels, so it works from any directory and
when the checkout is gone. It refuses a stack that still runs in an existing
worktree unless --force is set.`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			if project := flagProjectName(); project != "" && !projectInCheckout(project) {
				runProjectLifecycle(name, project, devstack.ProjectOptions{StopTimeout: opts.StopTimeout, LockWait: opts.LockWait, Force: force})
				return
			}
			stack, provider := openStack(cmd)
			var err error
			if name == "down" {
				err = stack.Down(context.Background(), provider, opts.Options)
			} else {
				err = stack.Stop(context.Background(), opts.Options)
			}
			if err != nil {
				log.Fatal(err)
			}
			log.Infof("Stack %s: services stopped", name)
		},
	}
	cmd.Flags().DurationVar(&opts.StopTimeout, "timeout", 20*time.Second, "Grace period before a service is killed")
	cmd.Flags().DurationVar(&opts.LockWait, "lock-wait", 10*time.Minute, "How long to wait for another lifecycle command on this worktree")
	cmd.Flags().BoolVar(&force, "force", false, "With --project, also stop a stack that runs in an existing worktree")
	return cmd
}

func newStackStatusCommand() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "status",
		Short: "Show the services, ports, URLs and health (exit 0 ready, 2 not ready, 1 no stack)",
		Args:  cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			stack, _ := openStack(cmd)
			status, err := stack.Status()
			if err != nil {
				log.Fatal(err)
			}
			if status == nil {
				if asJSON {
					fmt.Println("null")
				} else {
					log.Infof("No dev stack has been started in %s; run 'ods stack up' to start one, or 'ods stack ls' to find stacks on this machine", stack.Root)
				}
				os.Exit(1)
			}
			printStackStatus(status, asJSON)
			if !status.Ready {
				exitHook(2)
			}
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Print the status as JSON")
	return cmd
}

func newStackLogsCommand() *cobra.Command {
	var lines int
	var follow bool
	cmd := &cobra.Command{
		Use:   "logs [service...]",
		Short: "Show service logs (names as in `ods stack status`)",
		Args:  cobra.ArbitraryArgs,
		Run: func(cmd *cobra.Command, args []string) {
			stack, _ := openStack(cmd)
			if err := runStackLogs(stack, args, lines, follow); err != nil {
				log.Fatal(err)
			}
		},
	}
	cmd.Flags().IntVar(&lines, "lines", 80, "Lines to show from the end of each log")
	cmd.Flags().BoolVar(&follow, "follow", false, "Follow the logs")
	return cmd
}

func newStackPlanCommand() *cobra.Command {
	opts := &stackOptions{}
	cmd := &cobra.Command{
		Use:   "plan",
		Short: "Print the services a profile would run, without starting them",
		Args:  cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			stack, provider := openStack(cmd)
			st, err := stack.ReadState()
			if err != nil {
				log.Fatal(err)
			}
			ports := map[string]int{}
			if st != nil {
				ports = st.Ports
			}
			specs, err := provider.Plan(stack.Root, ports, devstack.Env{}, opts.WithDefaults())
			if err != nil {
				log.Fatal(err)
			}
			for _, sp := range specs {
				fmt.Printf("%s (%s): cd %s && %s\n", sp.Slug, sp.Name, sp.Dir, strings.Join(sp.Command, " "))
			}
		},
	}
	addStackPlanFlags(cmd, opts)
	return cmd
}

// openStack resolves the stack of the current worktree and its provider.
// Shared mode is the default; flags select isolated or frontend state.
func openStack(cmd *cobra.Command) (*devstack.Stack, *stackProvider) {
	cwd, err := os.Getwd()
	if err != nil {
		log.Fatal(err)
	}
	stack, err := devstack.Open(cwd, flagProjectName(), runtimeMode())
	if err != nil {
		log.Fatal(err)
	}
	if stack.Mode != devstack.OwnData {
		if own, err := devstack.Open(cwd, "", devstack.OwnData); err == nil {
			if st, err := own.ReadState(); err == nil && st != nil && st.Servers != "" {
				log.Warnf("This worktree has an own-data stack (%s); add --own-data to run this command on it", st.Project)
			}
		}
	}
	stack.Registry = &devstack.Registry{Dir: filepath.Join(paths.DataDir(), "stack")}
	return stack, &stackProvider{stack: stack}
}

func printStackStatus(status *devstack.Status, asJSON bool) {
	if asJSON {
		data, err := json.MarshalIndent(status, "", "  ")
		if err != nil {
			log.Fatal(err)
		}
		fmt.Println(string(data))
		return
	}
	fmt.Printf("project: %s\nprofile: %s\nphase:   %s\nready:   %t\n", status.Project, status.Profile, status.Phase, status.Ready)
	fmt.Printf("checkout: %s\n", status.Root)
	if status.ModelServer != "" {
		fmt.Printf("shared model server: %s\n", status.ModelServer)
	}
	if status.Servers != "" {
		fmt.Printf("shared servers: %s (database %s)\n", status.Servers, status.Data["POSTGRES_DB"])
	}
	names := make([]string, 0, len(status.URLs))
	for name := range status.URLs {
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		fmt.Printf("%-8s %s\n", name+":", status.URLs[name])
	}
	for _, svc := range status.Services {
		detail := ""
		switch {
		case svc.State == devstack.StateSkipped:
			detail = svc.Reason
		case svc.Healthy != nil && *svc.Healthy:
			detail = "healthy"
		case svc.Healthy != nil:
			detail = "unhealthy"
		}
		fmt.Printf("%-8s %-28s pid %-7d %s\n", svc.State, svc.Slug, svc.PID, detail)
		if svc.LogTail != "" {
			fmt.Printf("         log: %s\n", svc.Log)
			for _, line := range strings.Split(svc.LogTail, "\n") {
				fmt.Printf("         | %s\n", line)
			}
		}
	}
	for _, e := range status.Errors {
		fmt.Printf("error:   %s\n", e)
	}
}

func runStackLogs(stack *devstack.Stack, services []string, lines int, follow bool) error {
	st, err := stack.ReadState()
	if err != nil {
		return err
	}
	if st == nil {
		return errors.New("no dev stack has been started in this worktree")
	}
	var files []string
	for _, rec := range st.Services {
		if rec.Log == "" {
			continue
		}
		if len(services) == 0 {
			files = append(files, rec.Log)
			continue
		}
		for _, want := range services {
			if rec.Slug == want || rec.Name == want {
				files = append(files, rec.Log)
			}
		}
	}
	if len(files) == 0 {
		return fmt.Errorf("no logs for %s", strings.Join(services, ", "))
	}
	args := []string{"-n", fmt.Sprint(lines)}
	if follow {
		args = append(args, "-F")
	}
	tail := exec.Command("tail", append(args, files...)...)
	tail.Stdout = os.Stdout
	tail.Stderr = os.Stderr
	return tail.Run()
}

type stackProvider struct {
	stack *devstack.Stack
}

func (p *stackProvider) Prepare(ctx context.Context) error {
	for _, tool := range []string{"uv", "bun", "docker"} {
		if _, err := exec.LookPath(tool); err != nil {
			return fmt.Errorf("%s is not installed", tool)
		}
	}
	if err := runInDir(ctx, p.stack.Root, "docker", "info"); err != nil {
		return fmt.Errorf("docker is not running: %w", err)
	}
	log.Info("Syncing Python dependencies (uv sync --frozen)...")
	if err := runInDir(ctx, p.stack.Root, "uv", "sync", "--frozen"); err != nil {
		return err
	}
	return prepareWebDirOutput(filepath.Join(p.stack.Root, "web"), os.Stderr)
}

func runInDir(ctx context.Context, dir, name string, args ...string) error {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Stdout = os.Stderr
	cmd.Stderr = os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("%s %s: %w", name, strings.Join(args, " "), err)
	}
	return nil
}

// stackModelServers are the Compose model servers that a stack's own project
// does not run. The stack uses the shared inference server, which also
// serves indexing.
var stackModelServers = []string{docker.InferenceModelServer.Name, docker.IndexingModelServer.Name}

// InfraPorts requests one durable host port per exposed infrastructure
// port. A container that already runs keeps its mapped port.
func (p *stackProvider) InfraPorts(project string) ([]devstack.PortRequest, error) {
	var reqs []devstack.PortRequest
	for _, svc := range docker.InfraServices {
		if slices.Contains(stackModelServers, svc.Name) {
			continue
		}
		container := docker.ContainerName(project, svc.Name)
		for _, spec := range svc.Ports {
			req := devstack.PortRequest{Name: spec.ComposeVar, Preferred: spec.DefaultHost}
			if port, err := docker.GetHostPort(container, spec.ContainerPort); err == nil {
				req.Fixed = port
			}
			reqs = append(reqs, req)
		}
	}
	return reqs, nil
}

func (p *stackProvider) AppPorts(opts devstack.Options) []devstack.PortRequest {
	return devstack.AppPortRequests(opts)
}

// devModelServerImage is built from main, so it bundles the checkout's default
// embedding model. The release image (`latest`) can lack it and then downloads
// it from Hugging Face on the first embed, unauthenticated, which stalls or
// breaks a fresh stack when the download is throttled.
const devModelServerImage = "onyxdotapp/onyx-model-server:edge"

// modelServerImage is the image the compose files select for the model
// server, with the dev image unless the caller chose an image or a tag.
func modelServerImage(getenv func(string) string) string {
	if image := getenv("ONYX_MODEL_SERVER_IMAGE"); image != "" {
		return image
	}
	if tag := getenv("IMAGE_TAG"); tag != "" {
		return "onyxdotapp/onyx-model-server:" + tag
	}
	return devModelServerImage
}

// ComposeUp starts the infrastructure on the leased ports. The model servers
// of the stack's own project are removed, because the stack uses the shared
// model server or a local one.
func (p *stackProvider) ComposeUp(_ context.Context, ports map[string]int) error {
	composePorts := map[string]string{}
	for _, svc := range docker.InfraServices {
		for _, spec := range svc.Ports {
			if port, ok := ports[spec.ComposeVar]; ok {
				composePorts[spec.ComposeVar] = fmt.Sprint(port)
			}
		}
	}
	remove := append(append(baseArgs("dev", p.stack.Project), "rm", "--stop", "--force"), stackModelServers...)
	if err := execDockerComposeOutput(remove, nil, os.Stderr); err != nil {
		return err
	}
	composeOpts := &ComposeOptions{Wait: true, Infra: true, Ports: composePorts, ExcludeServices: stackModelServers, Output: os.Stderr}
	if err := runComposeTarget("dev", composeOpts, devstack.Target{Root: p.stack.Root, Project: p.stack.Project}); err != nil {
		return err
	}
	// The dev stack runs the object store only.
	return dotenv.Remove(filepath.Join(p.stack.Root, ".vscode", ".env"), legacyEndpointVar)
}

// ModelServer keys the shared project by image, so stacks with different
// model server images do not share one. The server serves only when its
// health check passes.
func (p *stackProvider) ModelServer() (string, devstack.PortRequest, bool) {
	project := devstack.ModelServerProject(modelServerImage(os.Getenv))
	spec := docker.InferenceModelServer.Ports[0]
	req := devstack.PortRequest{Name: spec.ComposeVar, Preferred: spec.DefaultHost}
	container := docker.ContainerName(project, docker.InferenceModelServer.Name)
	port, err := docker.GetHostPort(container, spec.ContainerPort)
	if err != nil {
		return project, req, false
	}
	req.Fixed = port
	health, err := exec.Command("docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{end}}", container).Output()
	return project, req, err == nil && strings.TrimSpace(string(health)) == "healthy"
}

// PullModelServer refreshes the dev image, because edge is a moving tag and
// compose reuses a cached image. A failed pull (offline) keeps the cached
// image. A chosen image is not pulled.
func (p *stackProvider) PullModelServer(context.Context) error {
	image := modelServerImage(os.Getenv)
	if image != devModelServerImage {
		return nil
	}
	pull := append(baseArgs("dev", devstack.ModelServerProject(image)), "pull", "--ignore-pull-failures", docker.InferenceModelServer.Name)
	return execDockerComposeOutput(pull, []string{"ONYX_MODEL_SERVER_IMAGE=" + image}, os.Stderr)
}

// ModelServerUp gives a running server that is not yet healthy the same
// health wait as a new one, and recreates it only when that wait fails. A
// stopped container is always recreated, so it cannot keep an old port
// binding or image.
func (p *stackProvider) ModelServerUp(_ context.Context, project string, port int, running bool) error {
	spec := docker.InferenceModelServer.Ports[0]
	env := []string{"ONYX_MODEL_SERVER_IMAGE=" + modelServerImage(os.Getenv), fmt.Sprintf("%s=%d", spec.ComposeVar, port)}
	up := append(baseArgs("dev", project), "up", "-d", "--wait")
	if running {
		log.Infof("Waiting for the shared model server %s on port %d", project, port)
		if err := execDockerComposeOutput(append(up, "--no-recreate", docker.InferenceModelServer.Name), env, os.Stderr); err == nil {
			return nil
		}
	}
	log.Infof("Starting the shared model server %s on port %d", project, port)
	return execDockerComposeOutput(append(up, "--force-recreate", docker.InferenceModelServer.Name), env, os.Stderr)
}

// serversOverride raises the Postgres connection limit and the number of
// Redis databases of the shared servers, because they serve many stacks.
var serversOverride = fmt.Sprintf(`services:
  relational_db:
    command: -c max_connections=1000 -c jit=off
  cache:
    command: redis-server --save "" --appendonly no --databases %d
`, devstack.ServersRedisDatabases)

// ServersUp starts the shared servers from this checkout's Compose files. It
// keeps a container that exists, so the servers keep serving the stacks of
// other checkouts, whose Compose files can differ.
func (p *stackProvider) ServersUp(_ context.Context, project string, ports map[string]int) error {
	override, err := os.CreateTemp("", "ods-servers-*.yml")
	if err != nil {
		return err
	}
	defer func() { _ = os.Remove(override.Name()) }()
	_, writeErr := override.WriteString(serversOverride)
	if err := errors.Join(writeErr, override.Close()); err != nil {
		return err
	}
	args := append(baseArgs("dev", project), "-f", override.Name(), "up", "-d", "--wait", "--no-recreate")
	var env []string
	for _, svc := range docker.InfraServices {
		if slices.Contains(stackModelServers, svc.Name) {
			continue
		}
		args = append(args, svc.Name)
		for _, spec := range svc.Ports {
			env = append(env, fmt.Sprintf("%s=%d", spec.ComposeVar, ports[spec.ComposeVar]))
		}
	}
	log.Infof("Starting the shared servers %s", project)
	if err := execDockerComposeOutput(args, env, os.Stderr); err != nil {
		return err
	}
	// The shared servers run the object store only.
	return dotenv.Remove(filepath.Join(p.stack.Root, ".vscode", ".env"), legacyEndpointVar)
}

// PrepareData creates the stack's database on the shared servers, as the
// Postgres user of this checkout, and empties its Redis databases.
func (p *stackProvider) PrepareData(_ context.Context, project string, data map[string]string, flushRedis bool) error {
	fileEnv, err := devstack.LoadEnvFile(filepath.Join(p.stack.Root, ".vscode", ".env"))
	if err != nil {
		return err
	}
	config := postgres.NewConfigFromEnvironment(append(fileEnv, os.Environ()...))
	db := docker.ContainerName(project, docker.RelationalDB.Name)
	name := data["POSTGRES_DB"]
	psql := []string{"psql", "-U", config.User, "-d", "postgres", "-tAc"}
	exists, err := docker.ExecOutput(db, append(psql, fmt.Sprintf("SELECT 1 FROM pg_database WHERE datname = '%s'", name))...)
	if err != nil {
		return fmt.Errorf("check database %s: %w", name, err)
	}
	if strings.TrimSpace(exists) != "1" {
		log.Infof("Creating database %s on the shared servers", name)
		if _, err := docker.ExecOutput(db, append(psql, "CREATE DATABASE "+postgres.QuoteIdentifier(name))...); err != nil {
			return fmt.Errorf("create database %s: %w", name, err)
		}
	}
	if !flushRedis {
		return nil
	}
	cache := docker.ContainerName(project, "cache")
	for _, key := range []string{"REDIS_DB_NUMBER", "REDIS_DB_NUMBER_CELERY_RESULT_BACKEND", "REDIS_DB_NUMBER_CELERY"} {
		if _, err := docker.ExecOutput(cache, "redis-cli", "-n", data[key], "FLUSHDB"); err != nil {
			return fmt.Errorf("empty Redis database %s: %w", data[key], err)
		}
	}
	return nil
}

func (p *stackProvider) ComposeDown(context.Context) error {
	return runComposeTarget("dev", &ComposeOptions{Down: true}, devstack.Target{Root: p.stack.Root, Project: p.stack.Project})
}

func (p *stackProvider) PrepareService(ctx context.Context, sp devstack.Spec) error {
	return prepareAPIService(ctx, sp)
}

func (p *stackProvider) MigrationsPending(ctx context.Context, env []string) (bool, error) {
	return alembic.MigrationsPending(ctx, p.stack.Root, env)
}

// Migrate runs alembic with the stack's explicit database host and port.
func (p *stackProvider) Migrate(ctx context.Context, env []string) error {
	bin, err := alembic.FindAlembicBinary()
	if err != nil {
		return err
	}
	log.Infof("Running migrations against %s:%s", devstack.EnvValue(env, "POSTGRES_HOST"), devstack.EnvValue(env, "POSTGRES_PORT"))
	cmd := exec.CommandContext(ctx, bin, "upgrade", "head")
	cmd.Dir = filepath.Join(p.stack.Root, "backend")
	cmd.Env = env
	var output commandOutputTail
	writer := io.MultiWriter(os.Stderr, &output)
	cmd.Stdout, cmd.Stderr = writer, writer
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("alembic upgrade head: %w\n%s", err, lastLines(string(output.data), 20))
	}
	return nil
}

type commandOutputTail struct {
	data []byte
}

func (b *commandOutputTail) Write(p []byte) (int, error) {
	const limit = 64 * 1024
	n := len(p)
	if n >= limit {
		b.data = append(b.data[:0], p[n-limit:]...)
		return n, nil
	}
	if overflow := len(b.data) + n - limit; overflow > 0 {
		copy(b.data, b.data[overflow:])
		b.data = b.data[:len(b.data)-overflow]
	}
	b.data = append(b.data, p...)
	return n, nil
}

func lastLines(text string, n int) string {
	lines := strings.Split(strings.TrimRight(text, "\n"), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, "\n")
}

func (p *stackProvider) Plan(root string, ports map[string]int, env devstack.Env, opts devstack.Options) ([]devstack.Spec, error) {
	launch, err := devstack.LoadLaunch(filepath.Join(root, ".vscode", "launch.json"))
	if err != nil {
		return nil, err
	}
	return devstack.LaunchPlan(root, launch, ports, env, opts)
}

// InfraEnv maps the leased infrastructure ports to the variables the app
// reads, the same way `ods env` does.
func (p *stackProvider) InfraEnv(ports map[string]int) map[string]string {
	values := map[string]string{}
	for _, svc := range docker.InfraServices {
		for _, spec := range svc.Ports {
			port, ok := ports[spec.ComposeVar]
			if !ok || spec.AppVar == "" {
				continue
			}
			values[spec.AppVar] = spec.AppValue(port)
		}
	}
	return values
}
