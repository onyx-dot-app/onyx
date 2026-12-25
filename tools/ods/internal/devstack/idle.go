package devstack

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"
)

var agentCommands = []string{"claude", "codex", "opencode", "cursor-agent"}

// AgentDirs returns the working directory of each running coding agent. It
// reads /proc on Linux and lsof on macOS. It fails on other systems and when
// the lookup cannot run, because an empty list would make every stack look
// idle.
func AgentDirs() ([]string, error) {
	var dirs []string
	switch runtime.GOOS {
	case "linux":
		procs, err := filepath.Glob("/proc/[0-9]*")
		if err != nil || len(procs) == 0 {
			return nil, fmt.Errorf("cannot read /proc to find coding agents: %v", err)
		}
		for _, proc := range procs {
			// A process can rename itself, so the executable name also counts.
			comm, _ := os.ReadFile(filepath.Join(proc, "comm"))
			exe, _ := os.Readlink(filepath.Join(proc, "exe"))
			if !isAgentCommand(strings.TrimSpace(string(comm))) && (exe == "" || !isAgentCommand(filepath.Base(exe))) {
				continue
			}
			dir, err := os.Readlink(filepath.Join(proc, "cwd"))
			switch {
			case err == nil:
				dirs = append(dirs, dir)
			case errors.Is(err, os.ErrNotExist):
			case errors.Is(err, os.ErrPermission):
				// Another user's agent cannot work in this user's worktree.
			default:
				return nil, fmt.Errorf("cannot read the working directory of agent %s: %w", filepath.Base(proc), err)
			}
		}
	case "darwin":
		args := []string{"-a", "-d", "cwd", "-Fn"}
		for _, name := range agentCommands {
			args = append(args, "-c", name)
		}
		out, err := exec.Command("lsof", args...).Output()
		// lsof exits 1 with no output when no process matches.
		var exitErr *exec.ExitError
		noMatch := errors.As(err, &exitErr) && exitErr.ExitCode() == 1 && len(out) == 0
		if err != nil && !noMatch {
			return nil, fmt.Errorf("cannot run lsof to find coding agents: %w", err)
		}
		for _, line := range strings.Split(string(out), "\n") {
			if dir, ok := strings.CutPrefix(line, "n"); ok && dir != "" {
				dirs = append(dirs, dir)
			}
		}
	default:
		return nil, fmt.Errorf("finding coding agents is not supported on %s", runtime.GOOS)
	}
	return dirs, nil
}

func isAgentCommand(name string) bool {
	for _, agent := range agentCommands {
		if name == agent {
			return true
		}
	}
	return false
}

// LastActivity is the latest sign of work on a stack: its start or last
// `stack up`, `restart` or `stop` (which rewrite the state), a Git
// operation in its checkout (commit, checkout, add, rebase), or a change to a
// modified, deleted or untracked file. A coding agent that runs in the checkout counts
// as activity at now. Ignored files such as logs do not count, because a
// running stack writes them while nobody works. It fails when Git cannot read
// the checkout, because missed edits would make the stack look idle.
//
// With idleAgents set, the last agent turn recorded in the checkout is also
// activity, and a running agent counts as activity at now only if that turn is
// not older than idleAgents. An agent in a checkout with no recorded turn
// always counts, because not every agent runs the hook that records turns.
func LastActivity(row StackRow, agentDirs []string, idleAgents time.Duration, now time.Time) (time.Time, error) {
	latest := row.Since
	if row.state != nil && row.state.UpdatedAt.After(latest) {
		latest = row.state.UpdatedAt
	}
	if row.Root == "" || !row.RootExists {
		return latest, nil
	}
	roots := []string{row.Root}
	if resolved, err := filepath.EvalSymlinks(row.Root); err == nil && resolved != row.Root {
		roots = append(roots, resolved)
	}
	agentRuns := false
	for _, dir := range agentDirs {
		for _, root := range roots {
			if dir == root || strings.HasPrefix(dir, root+string(filepath.Separator)) {
				agentRuns = true
			}
		}
	}
	if agentRuns && idleAgents == 0 {
		return now, nil
	}
	later := func(t time.Time) {
		if t.After(latest) {
			latest = t
		}
	}
	gitDir, err := gitOutput(row.Root, "rev-parse", "--absolute-git-dir")
	if err != nil {
		return latest, fmt.Errorf("cannot read the Git directory of %s: %w", row.Root, err)
	}
	if idleAgents > 0 {
		turn := lastAgentTurn(gitDir)
		if agentRuns && (turn.IsZero() || !turn.Before(now.Add(-idleAgents))) {
			return now, nil
		}
		later(turn)
	}
	for _, name := range []string{"HEAD", "index"} {
		if info, err := os.Stat(filepath.Join(gitDir, name)); err == nil {
			later(info.ModTime())
		}
	}
	later(lastReflogEntry(filepath.Join(gitDir, "logs", "HEAD")))
	cmd := exec.Command("git", "ls-files", "-z", "--modified", "--others", "--exclude-standard")
	cmd.Dir = row.Root
	out, err := cmd.Output()
	if err != nil {
		return latest, fmt.Errorf("cannot list the changed files of %s: %w", row.Root, err)
	}
	for _, name := range strings.Split(string(out), "\x00") {
		if name == "" {
			continue
		}
		path := filepath.Join(row.Root, name)
		info, err := os.Lstat(path)
		for dir := filepath.Dir(path); errors.Is(err, os.ErrNotExist) && strings.HasPrefix(dir, row.Root); dir = filepath.Dir(dir) {
			info, err = os.Stat(dir)
		}
		if err == nil {
			later(info.ModTime())
		}
	}
	return latest, nil
}

// lastAgentTurn returns the time of the last prompt or edit that
// .agents/hooks/pre_commit_on_stop.py recorded for a checkout, or zero when it
// recorded none. The hook also writes *.turn files, but it keeps those of every
// worktree in the main checkout, so they do not show where the agent worked.
func lastAgentTurn(gitDir string) time.Time {
	var latest time.Time
	entries, _ := os.ReadDir(filepath.Join(gitDir, "agent-turns"))
	for _, entry := range entries {
		if ext := filepath.Ext(entry.Name()); ext != ".json" && ext != ".edits" {
			continue
		}
		if info, err := entry.Info(); err == nil && info.ModTime().After(latest) {
			latest = info.ModTime()
		}
	}
	return latest
}

// lastReflogEntry returns the time in the last entry of a reflog, or zero when
// it has no entry. The file time is not a sign of work: `git gc`, which a
// `git fetch` can start, rewrites the reflog of every worktree. When the last
// entry cannot be read, the file time is used, so that a stack in use is not
// stopped by mistake.
func lastReflogEntry(path string) time.Time {
	info, err := os.Stat(path)
	if err != nil || info.Size() == 0 {
		return time.Time{}
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return info.ModTime()
	}
	lines := strings.Split(strings.TrimRight(string(data), "\n"), "\n")
	// An entry is "<old> <new> <name> <email> <unix seconds> <zone>\t<message>".
	entry, _, _ := strings.Cut(lines[len(lines)-1], "\t")
	fields := strings.Fields(entry)
	if len(fields) < 2 {
		return info.ModTime()
	}
	seconds, err := strconv.ParseInt(fields[len(fields)-2], 10, 64)
	if err != nil {
		return info.ModTime()
	}
	return time.Unix(seconds, 0)
}

// Idle reports whether row is a running isolated stack in an existing
// worktree with no activity since cutoff. Shared stacks serve several
// worktrees, so they are never idle by this rule.
func Idle(row StackRow, cutoff time.Time, activity func(StackRow) time.Time) bool {
	if (row.Mode != Isolated && row.Mode != OwnData) || row.state == nil || !row.Running() || !row.RootExists || !row.Worktree {
		return false
	}
	switch row.Status {
	case StatusActive, StatusAppStopped, StatusInfraOnly:
	default:
		return false
	}
	return activity(row).Before(cutoff)
}
