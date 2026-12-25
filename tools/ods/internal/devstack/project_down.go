package devstack

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
)

// ComposeDownFunc runs `docker compose -p project down` for a project.
type ComposeDownFunc func(ctx context.Context, project string, volumes bool) error

// ProjectOptions tune StopProject, DownProject and CleanupRow.
type ProjectOptions struct {
	StopTimeout time.Duration
	LockWait    time.Duration
	// Force stops a stack that still runs in an existing worktree.
	Force bool
	// Volumes also removes the Compose volumes.
	Volumes bool
	// IdleCutoff, when set, stops the stack only if it still has no activity
	// since the cutoff after the locks are held. Otherwise CleanupRow returns
	// ErrNotIdle.
	IdleCutoff time.Time
	// IdleAgents is the idleAgents argument of LastActivity for that check.
	IdleAgents time.Duration
	Discover   DiscoverOptions
}

// ErrNotIdle reports that a stack selected as idle had activity before it
// was stopped.
var ErrNotIdle = errors.New("the stack is no longer idle")

// ProjectResult reports what a project stop or down changed.
type ProjectResult struct {
	Row             StackRow
	StoppedServices int
	ComposeDown     bool
	RemovedVolumes  bool
	ReleasedLeases  int
	RemovedOwner    bool
	// KeptData reports an own-data stack whose data stays on the shared
	// servers, also when volumes were to be removed.
	KeptData bool
}

// StopProject stops the application processes recorded for project,
// wherever its checkout is. The infrastructure keeps running.
func StopProject(ctx context.Context, registry *Registry, project string, opts ProjectOptions) (*ProjectResult, error) {
	row, err := FindProject(registry, project, opts.Discover)
	if err != nil {
		return nil, err
	}
	return CleanupRow(ctx, registry, row, nil, opts)
}

// DownProject stops the application processes and the Compose
// infrastructure of project, wherever its checkout is, then releases the
// stack's port leases. Volumes are kept unless opts.Volumes is set.
func DownProject(ctx context.Context, registry *Registry, project string, compose ComposeDownFunc, opts ProjectOptions) (*ProjectResult, error) {
	if compose == nil {
		return nil, errors.New("no Compose runner")
	}
	row, err := FindProject(registry, project, opts.Discover)
	if err != nil {
		return nil, err
	}
	return CleanupRow(ctx, registry, row, compose, opts)
}

// FindProject resolves the stack that owns a Compose project: the state
// named by its owner record, else any state that claims it, else its
// Docker containers.
func FindProject(registry *Registry, project string, opts DiscoverOptions) (StackRow, error) {
	project = docker.NormalizeProjectName(project)
	inv := Discover(registry, opts)
	ownerDir := ""
	if registry != nil {
		if owner := readOwner(ownerPath(registry, project)); owner.Err == nil {
			ownerDir = owner.StateDir
		}
	}
	var fallback *StackRow
	for i := range inv.Rows {
		row := &inv.Rows[i]
		if row.Project != project || row.Mode == Frontend || row.Status == StatusStaleLease {
			continue
		}
		if ownerDir != "" && row.StateDir == ownerDir {
			return *row, nil
		}
		if fallback == nil || (fallback.Infra == nil && row.Infra != nil) {
			fallback = row
		}
	}
	if fallback != nil {
		return *fallback, nil
	}
	if registry != nil && pathExists(ownerPath(registry, project)) {
		return StackRow{Project: project, OwnerRecord: ownerPath(registry, project), StateDir: ownerDir, Status: StatusOrphaned, Errors: []string{}}, nil
	}
	return StackRow{}, fmt.Errorf("no dev stack found for project %s; list stacks with 'ods stack ls --all'", project)
}

func ownerPath(registry *Registry, project string) string {
	return filepath.Join(registry.Dir, projectsDirName, ProjectName(project), ownerFileName)
}

// CleanupRow stops the live processes recorded for row and, with compose,
// runs Compose down for its project, releases its port leases, and removes
// the owner record of an orphan. It refuses a stack that still runs in an
// existing worktree unless opts.Force is set.
func CleanupRow(ctx context.Context, registry *Registry, row StackRow, compose ComposeDownFunc, opts ProjectOptions) (*ProjectResult, error) {
	result := &ProjectResult{Row: row}
	var stack *Stack
	if row.StateDir != "" && pathExists(row.StateDir) {
		stack = &Stack{StateDir: row.StateDir, Project: row.Project, Mode: row.Mode, Root: row.Root, Registry: registry}
		release, err := stack.Lock(ctx, "stack down --project", opts.LockWait)
		if err != nil {
			return nil, err
		}
		defer release()
	}
	if !opts.IdleCutoff.IsZero() && stack == nil {
		return nil, ErrNotIdle
	}
	infra := compose != nil && row.Mode != Frontend && row.Project != ""
	if lockDir := projectLockDir(registry, row, infra); lockDir != "" {
		lock := &Stack{StateDir: lockDir}
		release, err := lock.Lock(ctx, "stack down --project", opts.LockWait)
		if err != nil {
			return nil, err
		}
		defer release()
	}
	// The listing can be old, so the users are read again under the lock.
	if (row.Mode == SharedModelServer || row.Mode == SharedServers) && !opts.Force && registry != nil {
		uses, kind := usesModelServer(row.Project), "model server"
		if row.Mode == SharedServers {
			uses, kind = usesServers, "servers"
		}
		users, err := stackUsers(registry, "", uses, false)
		if err != nil {
			return nil, err
		}
		if len(users) > 0 {
			names := make([]string, 0, len(users))
			for _, user := range users {
				names = append(names, user.Project)
			}
			return nil, fmt.Errorf("the shared %s %s serves %s; it stops with the last of them, or add --force to stop it now", kind, row.Project, strings.Join(names, ", "))
		}
	}

	if stack != nil {
		st, err := stack.ReadState()
		if err != nil {
			return nil, err
		}
		if st != nil && st.Project != row.Project {
			return nil, fmt.Errorf("the state in %s now records project %s; run 'ods stack ls' again", row.StateDir, st.Project)
		}
		if !opts.IdleCutoff.IsZero() {
			if st == nil {
				return nil, ErrNotIdle
			}
			agents, err := AgentDirs()
			if err != nil {
				return nil, err
			}
			fresh := row
			fresh.state = st
			last, err := LastActivity(fresh, agents, opts.IdleAgents, time.Now())
			if err != nil {
				return nil, err
			}
			if !last.Before(opts.IdleCutoff) {
				return nil, ErrNotIdle
			}
		}
		if st != nil {
			if !opts.Force && liveInWorktree(st) {
				flag := ""
				switch row.Mode {
				case Isolated:
					flag = "--isolated "
				case OwnData:
					flag = "--own-data "
				}
				return nil, fmt.Errorf("project %s still runs in the worktree %s; run 'cd %s && ods %sstack down', or add --force to stop it from here", row.Project, st.Root, shellQuote(st.Root), flag)
			}
			for _, rec := range st.Services {
				if rec.Skipped == "" && groupIsOurs(rec) {
					result.StoppedServices++
				}
			}
			if err := stack.stopServices(opts.StopTimeout); err != nil {
				return result, err
			}
			if compose == nil && registry != nil && row.LeaseRoot != "" {
				if err := registry.ReleaseNames(row.LeaseRoot, appLeaseNames(st)); err != nil {
					return result, err
				}
			}
		}
	}
	if compose == nil {
		return result, nil
	}
	var volumeErr error
	elsewhere := false
	if infra {
		var err error
		if elsewhere, err = ownedElsewhere(registry, row); err != nil {
			return result, err
		}
	}
	// The volumes of the shared servers hold the data of every own-data
	// stack, so they are never removed here.
	volumes := opts.Volumes && row.Mode != SharedServers && row.Mode != OwnData
	if infra && !elsewhere {
		// An own-data stack has no containers; its data stays on the
		// shared servers.
		if row.Mode == OwnData {
			result.KeptData = true
		} else {
			if err := compose(ctx, row.Project, volumes); err != nil {
				return result, err
			}
			result.ComposeDown = true
		}
		if stack != nil && registry != nil {
			st, err := stack.ReadState()
			if err == nil && st != nil {
				err = stack.leaveServers(ctx, st, compose, opts.LockWait)
			}
			if err == nil && st != nil {
				err = stack.leaveModelServer(ctx, st, compose, opts.LockWait)
			}
			if err != nil {
				return result, err
			}
		}
		if volumes {
			// Compose exits 0 when Docker keeps a volume that a container uses.
			listVolumes := opts.Discover.ListVolumes
			if listVolumes == nil {
				listVolumes = docker.ListComposeVolumes
			}
			left, err := listVolumes()
			switch {
			case err != nil:
				volumeErr = fmt.Errorf("project %s: cannot check that its volumes were deleted: %w", row.Project, err)
			case left[row.Project] > 0:
				volumeErr = fmt.Errorf("project %s: Docker kept %d volume(s) that a container still uses; stop that container and run 'ods stack prune --volumes' again", row.Project, left[row.Project])
			default:
				result.RemovedVolumes = true
			}
		}
	}
	if registry == nil {
		return result, volumeErr
	}
	if row.LeaseRoot != "" {
		if err := registry.Release(row.LeaseRoot); err != nil {
			return result, err
		}
		result.ReleasedLeases = len(row.Leases)
	}
	// The owner record is the only link from a removed worktree to its
	// volumes, so it stays until the volumes are deleted.
	if row.Status == StatusOrphaned && (row.Project != "" || row.OwnerRecord != "") && (result.RemovedVolumes || (row.Volumes == 0 && !row.volumesUnknown)) {
		removed, err := removeOrphanOwner(registry, row)
		if err != nil {
			return result, err
		}
		result.RemovedOwner = removed
	}
	return result, volumeErr
}

func liveInWorktree(st *State) bool {
	if st.Root == "" || !pathExists(st.Root) || !inspectCheckout(st.Root).Worktree {
		return false
	}
	for _, rec := range st.Services {
		if rec.Skipped == "" && groupIsOurs(rec) {
			return true
		}
	}
	return false
}

func removeOrphanOwner(registry *Registry, row StackRow) (bool, error) {
	path := row.OwnerRecord
	if path == "" {
		path = ownerPath(registry, row.Project)
	}
	owner := readOwner(path)
	if errors.Is(owner.Err, os.ErrNotExist) {
		return false, nil
	}
	if owner.Err == nil && owner.StateDir != row.StateDir && pathExists(filepath.Join(owner.StateDir, stateFileName)) {
		return false, nil
	}
	if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
		return false, err
	}
	return true, nil
}

func projectLockDir(registry *Registry, row StackRow, infra bool) string {
	switch {
	case registry == nil:
		return ""
	case infra:
		return filepath.Join(registry.Dir, projectsDirName, ProjectName(row.Project))
	case row.Project == "" && row.OwnerRecord != "":
		return filepath.Dir(row.OwnerRecord)
	}
	return ""
}

// ownedElsewhere reports whether the project's owner record names another
// state that still claims the project, so row must not stop its containers.
func ownedElsewhere(registry *Registry, row StackRow) (bool, error) {
	if registry == nil || row.Project == "" {
		return false, nil
	}
	owner := readOwner(ownerPath(registry, row.Project))
	if errors.Is(owner.Err, os.ErrNotExist) {
		return false, nil
	}
	if owner.Err != nil {
		return false, fmt.Errorf("project %s: the owner record cannot be read (%w); repair or remove it, then run 'ods stack ls'", row.Project, owner.Err)
	}
	if owner.StateDir == row.StateDir {
		return false, nil
	}
	if _, err := os.Stat(filepath.Join(owner.StateDir, stateFileName)); errors.Is(err, os.ErrNotExist) {
		return false, nil
	} else if err != nil {
		return false, fmt.Errorf("project %s: cannot check the owner state in %s: %w", row.Project, owner.StateDir, err)
	}
	st, err := (&Stack{StateDir: owner.StateDir}).ReadState()
	if err != nil {
		return false, fmt.Errorf("project %s: the owner state in %s cannot be read (%w); repair or remove it, then run 'ods stack ls'", row.Project, owner.StateDir, err)
	}
	return st != nil && st.Project == row.Project, nil
}
