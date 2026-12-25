package devstack

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

func gitRepo(t *testing.T) string {
	t.Helper()
	root := t.TempDir()
	for _, args := range [][]string{
		{"init", "-q"},
		// A commit starts a detached `git maintenance` that creates and
		// removes .git/objects/maintenance.lock while age walks .git.
		{"config", "maintenance.auto", "false"},
		{"-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"},
	} {
		cmd := exec.Command("git", args...)
		cmd.Dir = root
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	writeFile(t, filepath.Join(root, ".gitignore"), "log/\n")
	return root
}

var reflogTime = regexp.MustCompile(`> \d+ `)

// age sets the time of each file, and of each HEAD reflog entry, to when.
func age(t *testing.T, root string, when time.Time) {
	t.Helper()
	err := filepath.Walk(root, func(path string, _ os.FileInfo, err error) error {
		if err != nil {
			return err
		}
		if strings.HasSuffix(path, filepath.Join("logs", "HEAD")) {
			data, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			data = reflogTime.ReplaceAll(data, fmt.Appendf(nil, "> %d ", when.Unix()))
			if err := os.WriteFile(path, data, 0o644); err != nil {
				return err
			}
		}
		return os.Chtimes(path, when, when)
	})
	if err != nil {
		t.Fatal(err)
	}
}

func writeFile(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

func lastActivity(t *testing.T, row StackRow, agents []string, now time.Time) time.Time {
	t.Helper()
	got, err := LastActivity(row, agents, 0, now)
	if err != nil {
		t.Fatal(err)
	}
	return got
}

func TestLastActivityFailsWhenGitCannotReadTheCheckout(t *testing.T) {
	root := gitRepo(t)
	if err := os.WriteFile(filepath.Join(root, ".git", "index"), []byte("corrupt"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := LastActivity(StackRow{Root: root, RootExists: true}, nil, 0, time.Now()); err == nil {
		t.Fatal("an unreadable index counted as no activity")
	}
}

func TestLastActivityCountsGitAndUntrackedEditsButNotIgnoredFiles(t *testing.T) {
	root := gitRepo(t)
	old := time.Now().Add(-48 * time.Hour)
	started := time.Now().Add(-24 * time.Hour)
	row := StackRow{Root: root, RootExists: true, Since: started}
	age(t, root, old)
	if got := lastActivity(t, row, nil, time.Now()); !got.Equal(started) {
		t.Fatalf("quiet checkout: activity %s, want the stack start %s", got, started)
	}

	writeFile(t, filepath.Join(root, "log", "api.log"), "line")
	if got := lastActivity(t, row, nil, time.Now()); !got.Equal(started) {
		t.Fatalf("an ignored log write counted as activity: %s", got)
	}

	writeFile(t, filepath.Join(root, "new.go"), "package x")
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("an untracked edit did not count: %s", got)
	}

	age(t, root, old)
	if err := os.Chtimes(filepath.Join(root, ".git", "HEAD"), time.Now(), time.Now()); err != nil {
		t.Fatal(err)
	}
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("a git operation did not count: %s", got)
	}

	tracked := filepath.Join(root, "docs", "tracked.md")
	writeFile(t, tracked, "x")
	for _, args := range [][]string{{"add", "docs"}, {"-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "docs"}} {
		cmd := exec.Command("git", args...)
		cmd.Dir = root
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	age(t, root, old)
	if err := os.Remove(tracked); err != nil {
		t.Fatal(err)
	}
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("a deleted tracked file did not count: %s", got)
	}

	nested := filepath.Join(root, "pkg", "sub", "gone.go")
	writeFile(t, nested, "x")
	for _, args := range [][]string{{"add", "pkg"}, {"-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "pkg"}} {
		cmd := exec.Command("git", args...)
		cmd.Dir = root
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	age(t, root, old)
	if err := os.RemoveAll(filepath.Join(root, "pkg")); err != nil {
		t.Fatal(err)
	}
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("a deleted tracked directory did not count: %s", got)
	}

	if got := lastActivity(t, StackRow{Root: "/nonexistent", Since: started}, nil, time.Now()); !got.Equal(started) {
		t.Fatalf("missing checkout: activity %s, want %s", got, started)
	}
}

func TestGitMaintenanceIsNotActivityButACommitIs(t *testing.T) {
	root := gitRepo(t)
	worktree := filepath.Join(t.TempDir(), "feature")
	git := func(dir string, args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-c", "user.name=t", "-c", "user.email=t@example.com"}, args...)...)
		cmd.Dir = dir
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	git(root, "worktree", "add", "-q", worktree)
	gitDir := filepath.Join(root, ".git", "worktrees", "feature")
	reflog := filepath.Join(gitDir, "logs", "HEAD")
	old := time.Now().Add(-48 * time.Hour)
	started := time.Now().Add(-24 * time.Hour)
	row := StackRow{Root: worktree, RootExists: true, Since: started}

	for _, args := range [][]string{{"reflog", "expire", "--all"}, {"gc", "-q"}} {
		age(t, root, old)
		age(t, worktree, old)
		git(root, args...)
		info, err := os.Stat(reflog)
		if err != nil {
			t.Fatal(err)
		}
		if !info.ModTime().After(started) {
			t.Fatalf("git %v did not rewrite the reflog, so this test checks nothing", args)
		}
		if got := lastActivity(t, row, nil, time.Now()); !got.Equal(started) {
			t.Fatalf("git %v in the main checkout counted as activity: %s", args, got)
		}
	}

	git(worktree, "commit", "-q", "--allow-empty", "-m", "work")
	for _, name := range []string{"HEAD", "index", filepath.Join("logs", "HEAD")} {
		if err := os.Chtimes(filepath.Join(gitDir, name), old, old); err != nil {
			t.Fatal(err)
		}
	}
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("the reflog entry of a commit did not count: %s", got)
	}

	writeFile(t, reflog, "")
	if got := lastActivity(t, row, nil, time.Now()); !got.Equal(started) {
		t.Fatalf("an empty reflog counted as activity: %s", got)
	}
	writeFile(t, reflog, "not a reflog entry\n")
	if got := lastActivity(t, row, nil, time.Now()); !got.After(started) {
		t.Fatalf("the file time of an unreadable reflog did not count: %s", got)
	}
}

func TestIdleOnlyMatchesRunningIsolatedStacksInAWorktree(t *testing.T) {
	now := time.Now()
	cutoff := now.Add(-6 * time.Hour)
	quiet := func(StackRow) time.Time { return now.Add(-7 * time.Hour) }
	busy := func(StackRow) time.Time { return now.Add(-time.Hour) }
	base := StackRow{Mode: Isolated, state: &State{}, RootExists: true, Worktree: true, Status: StatusInfraOnly,
		Infra: &InfraCount{Running: 7, Total: 7}}

	if !Idle(base, cutoff, quiet) {
		t.Error("a quiet isolated stack is not idle")
	}
	if Idle(base, cutoff, busy) {
		t.Error("a stack with recent activity is idle")
	}
	ownData := base
	ownData.Mode = OwnData
	if !Idle(ownData, cutoff, quiet) {
		t.Error("a quiet own-data stack is not idle")
	}
	for name, change := range map[string]func(*StackRow){
		"shared":       func(r *StackRow) { r.Mode = Shared },
		"frontend":     func(r *StackRow) { r.Mode = Frontend },
		"compose-only": func(r *StackRow) { r.state = nil },
		"stopped":      func(r *StackRow) { r.Infra = &InfraCount{Total: 7}; r.Status = StatusStopped },
		"orphaned":     func(r *StackRow) { r.Status = StatusOrphaned },
		"not-worktree": func(r *StackRow) { r.Worktree = false },
	} {
		row := base
		change(&row)
		if Idle(row, cutoff, quiet) {
			t.Errorf("%s stack counted as idle", name)
		}
	}
}

func TestRestartingAStackWithRunningContainersCountsAsActivity(t *testing.T) {
	root := gitRepo(t)
	age(t, root, time.Now().Add(-48*time.Hour))
	m := &fakeMachine{alivePIDs: map[int]bool{61: true}}
	m.worktree(root, "feature")
	m.containers = onyxContainers("restarted-1", root, true, time.Now().Add(-7*time.Hour))
	state := isolatedState("/repo/.git", "restarted", "restarted-1", root, PhaseReady, 61)
	state.State.UpdatedAt = time.Now().Add(-10 * time.Minute)
	m.states = []stateRecord{state}
	row := rowFor(t, buildInventory(m.input()), "restarted-1")
	activity := func(r StackRow) time.Time { return lastActivity(t, r, nil, time.Now()) }
	if Idle(row, time.Now().Add(-6*time.Hour), activity) {
		t.Fatalf("a stack restarted 10 minutes ago counted as idle: since %s", row.Since)
	}
}

func TestLastActivityIsNowWhileAnAgentRunsInTheCheckout(t *testing.T) {
	root := gitRepo(t)
	age(t, root, time.Now().Add(-48*time.Hour))
	row := StackRow{Root: root, RootExists: true, Since: time.Now().Add(-24 * time.Hour)}
	now := time.Now()
	if got := lastActivity(t, row, []string{filepath.Join(root, "backend")}, now); !got.Equal(now) {
		t.Fatalf("an agent in a subdirectory did not count: %s", got)
	}
	if got := lastActivity(t, row, []string{root + "-other"}, now); got.Equal(now) {
		t.Fatal("an agent in a sibling directory with the same prefix counted")
	}
	link := filepath.Join(t.TempDir(), "link")
	if err := os.Symlink(root, link); err != nil {
		t.Fatal(err)
	}
	resolved, err := filepath.EvalSymlinks(root)
	if err != nil {
		t.Fatal(err)
	}
	linked := StackRow{Root: link, RootExists: true, Since: row.Since}
	if got := lastActivity(t, linked, []string{resolved}, now); !got.Equal(now) {
		t.Fatalf("an agent in the resolved path of a symlinked checkout did not count: %s", got)
	}
}

func TestIdleAgentsIgnoresAnAgentWithNoRecentTurn(t *testing.T) {
	now := time.Now()
	started := now.Add(-72 * time.Hour)
	for name, tc := range map[string]struct {
		files map[string]time.Duration
		agent bool
		want  time.Time
	}{
		"no recorded turn":               {agent: true, want: now},
		"recent prompt":                  {files: map[string]time.Duration{"a.json": time.Hour}, agent: true, want: now},
		"old prompt, recent edit":        {files: map[string]time.Duration{"a.json": 30 * time.Hour, "a.edits": time.Hour}, agent: true, want: now},
		"old turn":                       {files: map[string]time.Duration{"a.json": 48 * time.Hour, "b.json": 30 * time.Hour}, agent: true, want: now.Add(-30 * time.Hour)},
		"old turn before the start":      {files: map[string]time.Duration{"a.json": 96 * time.Hour}, agent: true, want: started},
		"turn file of another worktree":  {files: map[string]time.Duration{"a.json": 48 * time.Hour, "b.turn": 0}, agent: true, want: now.Add(-48 * time.Hour)},
		"recent turn, agent has stopped": {files: map[string]time.Duration{"a.json": time.Hour}, want: now.Add(-time.Hour)},
	} {
		t.Run(name, func(t *testing.T) {
			root := gitRepo(t)
			age(t, root, now.Add(-96*time.Hour))
			for file, ago := range tc.files {
				path := filepath.Join(root, ".git", "agent-turns", file)
				writeFile(t, path, "{}")
				if err := os.Chtimes(path, now.Add(-ago), now.Add(-ago)); err != nil {
					t.Fatal(err)
				}
			}
			row := StackRow{Root: root, RootExists: true, Since: started}
			var agents []string
			if tc.agent {
				agents = []string{root}
				if got := lastActivity(t, row, agents, now); !got.Equal(now) {
					t.Fatalf("without --idle-agents: activity %s, want now", got)
				}
			}
			got, err := LastActivity(row, agents, 24*time.Hour, now)
			if err != nil {
				t.Fatal(err)
			}
			if !got.Equal(tc.want) {
				t.Fatalf("activity %s, want %s", got, tc.want)
			}
		})
	}
}
