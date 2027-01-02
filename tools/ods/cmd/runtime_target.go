package cmd

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
)

func runtimeMode() devstack.Mode {
	switch {
	case rootIsolated:
		return devstack.Isolated
	case rootOwnData:
		return devstack.OwnData
	}
	return devstack.Shared
}

func resolveRuntimeTarget() (devstack.Target, error) {
	cwd, err := os.Getwd()
	if err != nil {
		return devstack.Target{}, err
	}
	return devstack.ResolveTarget(cwd, flagProjectName(), runtimeMode())
}

// requireOwnContainers refuses a command that changes or reads the
// containers of the target's own project when the target is an own-data
// stack, which has none.
func requireOwnContainers(target devstack.Target) error {
	if target.Mode == devstack.OwnData {
		return fmt.Errorf("own-data stacks have no containers of their own; they share the servers project %s, which 'ods --own-data stack up' manages", devstack.ServersProject)
	}
	return nil
}

// requireOwnData refuses to use the database or services of an own-data
// target before 'up' records its data on the shared servers, so a default
// database name never selects another database there.
func requireOwnData(target devstack.Target) error {
	if target.Mode == devstack.OwnData && target.Data == nil {
		return fmt.Errorf("own-data project %s has no data on the shared servers; run 'ods --own-data stack up' first", target.Project)
	}
	return nil
}

func stackForTarget(target devstack.Target) *devstack.Stack {
	return &devstack.Stack{Root: target.Root, Project: target.Project, StateDir: target.StateDir, Mode: target.Mode,
		ProjectExplicit: flagProjectName() != "", Registry: runtimeRegistry()}
}

func runtimeRegistry() *devstack.Registry {
	return &devstack.Registry{Dir: filepath.Join(paths.DataDir(), "stack")}
}

func lockRuntimeTarget(target devstack.Target, mutating bool) (func(), error) {
	stack := stackForTarget(target)
	release, err := stack.Lock(context.Background(), "runtime target", 30*time.Second)
	if err != nil {
		return nil, err
	}
	lockProject := stack.LockInfrastructure
	if !mutating {
		lockProject = stack.LockInfrastructureForRead
	}
	releaseProject, err := lockProject(context.Background(), 30*time.Second)
	if err != nil {
		release()
		return nil, err
	}
	if mutating {
		st, err := stack.ReadState()
		if err != nil {
			releaseProject()
			release()
			return nil, err
		}
		if err := validateRuntimeOwnership(target, st); err != nil {
			releaseProject()
			release()
			return nil, err
		}
	}
	return func() { releaseProject(); release() }, nil
}

func validateRuntimeOwnership(target devstack.Target, st *devstack.State) error {
	if !target.Managed && st != nil && st.Project == target.Project {
		return fmt.Errorf("project %s was claimed by %s after target selection; retry the command", target.Project, st.Root)
	}
	changed := target.Managed && (st == nil || st.Project != target.Project)
	foreign := st != nil && st.Project == target.Project && st.Root != target.Root
	if changed || foreign {
		owner := target.OwnerRoot
		if st != nil {
			owner = st.Root
		}
		return fmt.Errorf("project %s is managed by another checkout; run this command from %s", target.Project, owner)
	}
	return nil
}
