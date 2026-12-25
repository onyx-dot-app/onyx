package cmd

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"text/tabwriter"
	"time"

	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/prompt"
)

func newStackLsCommand() *cobra.Command {
	var asJSON, all, orphaned bool
	cmd := &cobra.Command{
		Use:   "ls",
		Short: "List every dev stack on this machine, with the command that stops each",
		Long: `List every Onyx dev stack on this machine, from any directory. ls reads
Docker, the project owner records, the stack state files and the port
leases. It takes no locks and changes nothing.

Statuses:
  orphaned     no worktree owns the stack any more, or no running stack
               uses the shared model server: stop it with
               'ods stack down --project NAME' or 'ods stack prune', or
               delete the volumes it left with 'ods stack prune --volumes'
  active       application processes run, or stacks use the shared
               model server
  app-stopped  infrastructure runs, 'ods stack stop' stopped the app
  infra-only   infrastructure runs, no application process does
  stopped      nothing runs (shown with --all)
  stale-lease  port leases that no stack uses (shown with --all)

Exit codes: 0 success, 3 when --orphaned finds an orphan, 1 when no
source could be read.`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			inv := discoverStacks()
			for _, warning := range inv.Warnings {
				log.Warn(warning)
			}
			if inv.Unreadable {
				log.Error("no stack source could be read")
				exitHook(1)
				return
			}
			rows := filterStackRows(inv.Rows, all, orphaned)
			if len(rows) == 0 && !asJSON {
				switch {
				case orphaned:
					log.Info("No orphaned dev stacks found")
				case all:
					log.Info("No dev stacks found on this machine; run 'ods stack up' in a worktree to start one")
				default:
					log.Info("No running dev stacks found; run 'ods stack ls --all' to include stopped stacks")
				}
				return
			}
			if asJSON {
				printJSON(rows)
			} else {
				printStackRows(os.Stdout, rows, time.Now())
				if hidden := len(filterStackRows(inv.Rows, true, orphaned)) - len(rows); hidden > 0 {
					log.Infof("%d stopped stack(s) or stale lease(s) hidden; run 'ods stack ls --all' to show them", hidden)
				}
			}
			if orphaned && len(rows) > 0 {
				exitHook(3)
			}
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "Print the stacks as a JSON array")
	cmd.Flags().BoolVar(&all, "all", false, "Also show stopped stacks and stale port leases")
	cmd.Flags().BoolVar(&orphaned, "orphaned", false, "Show only orphaned stacks")
	return cmd
}

func newStackPruneCommand() *cobra.Command {
	var yes, volumes bool
	var stopTimeout, lockWait, idle, idleAgents time.Duration
	cmd := &cobra.Command{
		Use:   "prune",
		Short: "Run 'down --project' for every orphaned stack, and with --idle every idle one (volumes are kept)",
		Long: `Run 'down --project' for every orphaned stack. Volumes are kept, and so is
the owner record that links a removed worktree to its volumes.

With --volumes, prune also deletes the Docker volumes of each orphan,
including a removed stack that left only its volumes. Idle stacks always
keep their volumes.

With --idle DURATION, prune also stops each isolated or own-data stack whose worktree had
no activity for DURATION. Activity is the stack start, a Git operation in the
worktree (commit, checkout, add, rebase), a change to a modified or untracked
file, or a running coding agent (claude, codex, opencode, cursor-agent) whose
working directory is in the worktree. prune checks the activity again after
it holds the stack lock, and skips a stack that had activity. Shared stacks
serve several worktrees and are never stopped as idle. Run 'ods stack up' in the worktree to start a
pruned stack again.

A tool can keep an agent process alive for days after its last turn. With
--idle-agents DURATION, a running agent counts as activity only if the
worktree had an agent prompt or agent edit within DURATION. The repo's agent
hook records these. If it recorded none in the worktree, a running agent always
counts. A turn that runs longer than DURATION with no edit looks idle, so use a
long DURATION such as 24h.`,
		Example: `  ods stack prune
  ods stack prune --idle 6h --yes
  ods stack prune --idle 6h --idle-agents 24h
  ods stack prune --volumes`,
		Args: cobra.NoArgs,
		Run: func(cmd *cobra.Command, args []string) {
			if idle < 0 {
				log.Fatal("--idle must not be negative")
			}
			if idleAgents < 0 {
				log.Fatal("--idle-agents must not be negative")
			}
			if idleAgents > 0 && idle == 0 {
				log.Fatal("--idle-agents needs --idle")
			}
			inv := discoverStacks()
			for _, warning := range inv.Warnings {
				log.Warn(warning)
			}
			now := time.Now()
			agents := []string{}
			if idle > 0 {
				var err error
				if agents, err = devstack.AgentDirs(); err != nil {
					log.Fatalf("--idle needs the running coding agents: %v", err)
				}
			}
			rows := pruneRows(inv.Rows, idle, volumes, now, func(row devstack.StackRow) time.Time {
				last, err := devstack.LastActivity(row, agents, idleAgents, now)
				if err != nil {
					log.Warnf("%s: not stopped as idle: %v", stackRowName(row), err)
					return now
				}
				return last
			})
			if !volumes {
				left := 0
				for _, row := range inv.Rows {
					if row.Status == devstack.StatusOrphaned && row.OnlyVolumes() {
						left++
					}
				}
				if left > 0 {
					log.Infof("%d removed stack(s) left only Docker volumes; 'ods stack prune --volumes' deletes them", left)
				}
			}
			if len(rows) == 0 {
				if idle > 0 {
					log.Infof("No orphaned stacks and no stacks idle for %s", idle)
				} else {
					log.Info("No orphaned stacks")
				}
				return
			}
			printStackRows(os.Stdout, rows, time.Now())
			if !yes && !prompt.Confirm(fmt.Sprintf("Stop %d orphaned or idle stack(s) and their containers? Volumes are kept. (yes/no): ", len(rows))) {
				log.Fatal("Aborted")
			}
			var orphans []devstack.StackRow
			for _, row := range rows {
				// The shared servers keep their volumes, and an own-data
				// stack has none: its data stays on the shared servers.
				if row.Status == devstack.StatusOrphaned && row.Mode != devstack.SharedServers && row.Mode != devstack.OwnData {
					orphans = append(orphans, row)
				}
			}
			if volumes && len(orphans) > 0 && !prompt.Confirm(fmt.Sprintf("Also DELETE the Docker volumes (database, index, files) of %s? (yes/no): ", stackRowNames(orphans))) {
				log.Fatal("Aborted")
			}
			registry := runtimeRegistry()
			failed := 0
			for _, row := range rows {
				// An idle stack still has its worktree, so it needs Force and keeps its volumes.
				orphan := row.Status == devstack.StatusOrphaned
				opts := devstack.ProjectOptions{StopTimeout: stopTimeout, LockWait: lockWait, Volumes: volumes && orphan, Force: !orphan}
				if !orphan {
					opts.IdleCutoff = now.Add(-idle)
					opts.IdleAgents = idleAgents
				}
				result, err := devstack.CleanupRow(context.Background(), registry, row, devstack.ComposeDownProject, opts)
				if errors.Is(err, devstack.ErrNotIdle) {
					log.Infof("%s: skipped, it had activity after it was listed", stackRowName(row))
					continue
				}
				if err != nil {
					log.Errorf("%s: %v", stackRowName(row), err)
					failed++
					continue
				}
				logProjectResult(result)
			}
			if failed > 0 {
				exitHook(1)
			}
		},
	}
	cmd.Flags().BoolVar(&yes, "yes", false, "Do not ask for confirmation (the --volumes confirmation is still asked)")
	cmd.Flags().BoolVar(&volumes, "volumes", false, "Also delete the Docker volumes of the orphaned stacks (idle stacks keep theirs)")
	cmd.Flags().DurationVar(&idle, "idle", 0, "Also stop isolated and own-data stacks whose worktree had no activity for this long, such as 6h")
	cmd.Flags().DurationVar(&idleAgents, "idle-agents", 0, "With --idle, ignore a running agent whose worktree had no agent prompt or edit for this long, such as 24h; a longer turn with no edit looks idle")
	cmd.Flags().DurationVar(&stopTimeout, "timeout", 20*time.Second, "Grace period before a service is killed")
	cmd.Flags().DurationVar(&lockWait, "lock-wait", 10*time.Minute, "How long to wait for another lifecycle command on a stack")
	return cmd
}

// pruneRows selects the orphaned stacks and, when idle is set, the stacks
// with no activity since now minus idle. An orphan with only volumes left has
// nothing to stop, so it is selected only when its volumes are deleted.
func pruneRows(rows []devstack.StackRow, idle time.Duration, volumes bool, now time.Time, activity func(devstack.StackRow) time.Time) []devstack.StackRow {
	kept := []devstack.StackRow{}
	for _, row := range rows {
		orphan := row.Status == devstack.StatusOrphaned && (volumes || !row.OnlyVolumes())
		if orphan || (idle > 0 && devstack.Idle(row, now.Add(-idle), activity)) {
			kept = append(kept, row)
		}
	}
	return kept
}

func discoverStacks() devstack.Inventory {
	var dirs []string
	if cwd, err := os.Getwd(); err == nil {
		dirs = append(dirs, cwd)
	}
	return devstack.Discover(runtimeRegistry(), devstack.DiscoverOptions{Dirs: dirs})
}

func filterStackRows(rows []devstack.StackRow, all, orphaned bool) []devstack.StackRow {
	kept := []devstack.StackRow{}
	for _, row := range rows {
		switch {
		case orphaned:
			if row.Status != devstack.StatusOrphaned {
				continue
			}
		case !all:
			if !row.Running() && (row.Status != devstack.StatusOrphaned || !row.OnlyVolumes()) {
				continue
			}
		}
		kept = append(kept, row)
	}
	return kept
}

func runProjectLifecycle(name, project string, opts devstack.ProjectOptions) {
	registry := runtimeRegistry()
	var result *devstack.ProjectResult
	var err error
	if name == "down" {
		result, err = devstack.DownProject(context.Background(), registry, project, devstack.ComposeDownProject, opts)
	} else {
		result, err = devstack.StopProject(context.Background(), registry, project, opts)
	}
	if result != nil {
		logProjectResult(result)
	}
	if err != nil {
		log.Fatal(err)
	}
}

// projectInCheckout reports whether the stack of the current checkout in
// the selected mode already records project, so the checkout path applies.
func projectInCheckout(project string) bool {
	cwd, err := os.Getwd()
	if err != nil {
		return false
	}
	mode := runtimeMode()
	stack, err := devstack.Open(cwd, project, mode)
	if err != nil {
		return false
	}
	st, err := stack.ReadState()
	if err != nil || st == nil || st.Project != stack.Project {
		return false
	}
	return mode != devstack.Shared || st.Root == stack.Root
}

func logProjectResult(result *devstack.ProjectResult) {
	parts := []string{fmt.Sprintf("%d service(s) stopped", result.StoppedServices)}
	switch {
	case result.RemovedVolumes:
		parts = append(parts, "containers and volumes removed")
	case result.ComposeDown:
		parts = append(parts, "containers removed")
	case result.KeptData:
		parts = append(parts, "its data kept on the shared servers")
	}
	if result.ReleasedLeases > 0 {
		parts = append(parts, fmt.Sprintf("%d port lease(s) released", result.ReleasedLeases))
	}
	if result.RemovedOwner {
		parts = append(parts, "owner record removed")
	}
	log.Infof("%s: %s", stackRowName(result.Row), strings.Join(parts, ", "))
}

func printJSON(value any) {
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println(string(data))
}

func printStackRows(out io.Writer, rows []devstack.StackRow, now time.Time) {
	if len(rows) == 0 {
		return
	}
	w := tabwriter.NewWriter(out, 0, 0, 2, ' ', 0)
	_, _ = fmt.Fprintln(w, "PROJECT\tSTATUS\tAPP\tINFRA\tWEB\tAGE\tROOT")
	statuses := map[string]bool{}
	for _, row := range rows {
		statuses[row.Status] = true
		app, infra, web := "-", "-", "-"
		if row.App != nil && row.App.Total > 0 {
			app = fmt.Sprintf("%d/%d", row.App.Running, row.App.Total)
		}
		if row.Infra != nil {
			infra = fmt.Sprintf("%d/%d", row.Infra.Running, row.Infra.Total)
			if row.Infra.Health != "" && row.Infra.Health != "healthy" {
				infra += " " + row.Infra.Health
			}
		}
		if row.Web != "" {
			web = row.Web
		}
		_, _ = fmt.Fprintf(w, "%s\t%s\t%s\t%s\t%s\t%s\t%s\n", stackRowName(row), row.Status, app, infra, web, formatAge(row.Since, now), displayRoot(row))
		for _, e := range row.Errors {
			_, _ = fmt.Fprintf(w, "  error: %s\t\t\t\t\t\t\n", e)
		}
		if len(row.Users) > 0 {
			_, _ = fmt.Fprintf(w, "  used by: %s\t\t\t\t\t\t\n", strings.Join(row.Users, ", "))
		}
	}
	_ = w.Flush()
	for _, row := range rows {
		if row.Next != "" {
			log.Infof("To stop %s (%s), run: %s", stackRowName(row), row.Status, row.Next)
		}
	}
	if statuses[devstack.StatusOrphaned] {
		log.Info("Orphaned stacks have no worktree; 'ods stack prune' stops all of them and keeps their volumes")
	}
}

func stackRowName(row devstack.StackRow) string {
	name := row.Project
	if name == "" {
		name = "-"
	}
	switch row.Mode {
	case devstack.Frontend:
		name += " (frontend)"
	case devstack.SharedModelServer:
		name += " (shared model server)"
	case devstack.SharedServers:
		name += " (shared servers)"
	}
	return name
}

func stackRowNames(rows []devstack.StackRow) string {
	names := make([]string, 0, len(rows))
	for _, row := range rows {
		names = append(names, stackRowName(row))
	}
	return strings.Join(names, ", ")
}

func formatAge(since, now time.Time) string {
	if since.IsZero() {
		return "-"
	}
	d := now.Sub(since)
	switch {
	case d < time.Minute:
		return fmt.Sprintf("%ds", max(0, int(d.Seconds())))
	case d < time.Hour:
		return fmt.Sprintf("%dm", int(d.Minutes()))
	case d < 24*time.Hour:
		return fmt.Sprintf("%dh", int(d.Hours()))
	}
	return fmt.Sprintf("%dd", int(d.Hours()/24))
}

func displayRoot(row devstack.StackRow) string {
	if row.Root == "" {
		return "-"
	}
	root := shortenPath(row.Root)
	switch {
	case !row.RootExists:
		root += " (missing)"
	case !row.Worktree && row.StateDir != "":
		root += " (not a worktree)"
	case row.Branch != "":
		root += " [" + row.Branch + "]"
	}
	return root
}

// shortenPath abbreviates the home directory and keeps the last two
// elements of a deep path.
func shortenPath(path string) string {
	prefix := ""
	rest := path
	if home, err := os.UserHomeDir(); err == nil && home != "" && (path == home || strings.HasPrefix(path, home+string(filepath.Separator))) {
		prefix, rest = "~", strings.TrimPrefix(path, home)
	}
	parts := strings.Split(strings.Trim(rest, string(filepath.Separator)), string(filepath.Separator))
	if len(parts) <= 3 {
		if prefix == "" {
			return path
		}
		return prefix + rest
	}
	sep := string(filepath.Separator)
	return prefix + sep + "…" + sep + strings.Join(parts[len(parts)-2:], sep)
}
