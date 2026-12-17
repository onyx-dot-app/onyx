package cmd

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/postgres"
)

func NewSeedCommand() *cobra.Command {
	cmd := &cobra.Command{Use: "seed", Short: "Manage local development examples"}
	var user string
	var clear, status bool
	chats := &cobra.Command{
		Use:   "chats --user EMAIL",
		Short: "Populate an existing local user's chat history with examples",
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			user = strings.TrimSpace(user)
			if user == "" {
				return fmt.Errorf("--user must name an existing local account")
			}
			target, err := resolveRuntimeTarget()
			if err != nil {
				return err
			}
			if err := requireOwnData(target); err != nil {
				return err
			}
			action := "seed"
			if clear {
				action = "clear"
			} else if status {
				action = "status"
			}
			env, err := seedEnvironment(target)
			if err != nil {
				return err
			}
			release, err := lockSeedDatabase(target, env, !status)
			if err != nil {
				return err
			}
			defer release()
			return runChatSeed(cmd, target, env, user, action)
		},
	}
	chats.Flags().StringVar(&user, "user", "", "Email of an existing local user")
	chats.Flags().BoolVar(&status, "status", false, "List seeded chat IDs without making changes")
	chats.Flags().BoolVar(&clear, "clear", false, "Clear unchanged demo chats for this user")
	chats.MarkFlagsMutuallyExclusive("status", "clear")
	cmd.AddCommand(chats)
	return cmd
}

func seedEnvironment(target devstack.Target) ([]string, error) {
	// An explicit database can point to a local scratch database outside ODS.
	if flagProjectName() != "" || runtimeMode() != devstack.Shared ||
		(os.Getenv("POSTGRES_DB") == "" && os.Getenv("POSTGRES_HOST") == "" && os.Getenv("POSTGRES_PORT") == "") {
		return target.Environment()
	}
	fileEnv, err := devstack.LoadEnvFile(filepath.Join(target.Root, ".vscode", ".env"))
	if err != nil {
		return nil, err
	}
	return devstack.MergeEnv(fileEnv, os.Environ()), nil
}

func lockSeedDatabase(target devstack.Target, env []string, mutating bool) (func(), error) {
	// libpq can select a different destination even with POSTGRES_HOST set.
	for _, key := range []string{"PGHOSTADDR", "PGSERVICE"} {
		if devstack.EnvValue(env, key) != "" {
			return nil, fmt.Errorf("unset %s before managing local demo chats", key)
		}
	}
	// Python interpolates these fields into a SQLAlchemy URL. Delimiters
	// and escapes can change the database or override the checked port.
	for _, key := range []string{"POSTGRES_USER", "POSTGRES_DB"} {
		if strings.ContainsAny(devstack.EnvValue(env, key), ":/?#@%\\\r\n") {
			return nil, fmt.Errorf("%s must not contain URL controls for local demo chats", key)
		}
	}
	config := postgres.NewConfigFromEnvironment(env)
	if !postgres.IsLoopbackHost(config.Host) {
		return nil, fmt.Errorf("demo chats require a local database")
	}
	port, err := strconv.Atoi(config.Port)
	if err != nil {
		return nil, fmt.Errorf("invalid POSTGRES_PORT")
	}
	registry := runtimeRegistry()
	owner, found, err := devstack.ResolveNamedDatabaseTarget(target.Root, port, config.Database, registry)
	if err != nil {
		return nil, err
	}
	if found {
		if owner.OwnerRoot != target.Root {
			return nil, fmt.Errorf("database %s is managed by another checkout; run this command from %s", config.Database, owner.OwnerRoot)
		}
		target = owner
	}
	// A scratch database has no owner. Never claim the fallback project.
	release, err := lockRuntimeTarget(target, found && mutating)
	if err != nil {
		return nil, err
	}
	// Neither a retained own-data database nor a scratch database counts as
	// a running user when the last active checkout stops the shared servers.
	shared := owner.Mode == devstack.OwnData
	if !found {
		sharedPort, err := registry.SharedDatabasePort()
		if err != nil {
			release()
			return nil, err
		}
		shared = sharedPort == port
	}
	if shared {
		releaseServers, err := registry.LockServers(context.Background(), 30*time.Second)
		if err != nil {
			release()
			return nil, err
		}
		releaseTarget := release
		release = func() { releaseServers(); releaseTarget() }
	}
	// The port can change hands while we wait for a stack to finish starting.
	current, managed, err := devstack.ResolveNamedDatabaseTarget(target.Root, port, config.Database, registry)
	if err != nil || managed != found || current.Project != owner.Project || current.StateDir != owner.StateDir || current.OwnerRoot != owner.OwnerRoot {
		release()
		if err != nil {
			return nil, err
		}
		return nil, fmt.Errorf("database port %d changed ownership while acquiring its lock; retry the command", port)
	}
	return release, nil
}

func runChatSeed(cmd *cobra.Command, target devstack.Target, env []string, user, action string) error {
	seed := exec.CommandContext(cmd.Context(), "uv", "run", "--frozen", "python", "-m", "scripts.chat_history_seeding", "--user="+user, "--action="+action)
	seed.Dir = filepath.Join(target.Root, "backend")
	seed.Env = env
	seed.Stdout = cmd.OutOrStdout()
	seed.Stderr = cmd.ErrOrStderr()
	return seed.Run()
}
