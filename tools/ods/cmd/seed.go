package cmd

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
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
			release, err := lockRuntimeTarget(target, !status)
			if err != nil {
				return err
			}
			defer release()
			env, err := seedEnvironment(target)
			if err != nil {
				return err
			}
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

func runChatSeed(cmd *cobra.Command, target devstack.Target, env []string, user, action string) error {
	seed := exec.CommandContext(cmd.Context(), "uv", "run", "--frozen", "python", "-m", "scripts.chat_history_seeding", "--user="+user, "--action="+action)
	seed.Dir = filepath.Join(target.Root, "backend")
	seed.Env = env
	seed.Stdout = cmd.OutOrStdout()
	seed.Stderr = cmd.ErrOrStderr()
	return seed.Run()
}
