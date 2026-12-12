package devstack

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	log "github.com/sirupsen/logrus"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
)

// The model servers hold no data, so every stack on the machine that runs
// the same image uses one inference server in its own Compose project. The
// stacks' services reach it on its published port for inference and for
// indexing, so no stack runs the indexing server.
const modelServerProjectPrefix = "ods-model-server-"

// ModelServerProject names the shared model server project of image.
func ModelServerProject(image string) string {
	sum := sha256.Sum256([]byte(image))
	return modelServerProjectPrefix + hex.EncodeToString(sum[:])[:8]
}

// modelServerDir holds the lock and is the lease owner of a shared model
// server. It is the infrastructure lock directory of the project, so
// `ods stack down --project` takes the same lock.
func modelServerDir(registry *Registry, project string) string {
	return filepath.Join(registry.Dir, projectsDirName, ProjectName(project))
}

// ComposeDownProject runs Compose down by project name alone, so it works
// when the checkout that started the project is gone.
var ComposeDownProject ComposeDownFunc = func(ctx context.Context, project string, volumes bool) error {
	args := []string{"compose", "-p", project, "down"}
	if volumes {
		args = append(args, "--volumes")
	}
	cmd := exec.CommandContext(ctx, "docker", args...)
	// A neutral directory keeps Compose from loading an unrelated compose file.
	cmd.Dir = os.TempDir()
	cmd.Stdout, cmd.Stderr = os.Stderr, os.Stderr
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("docker %s: %w", strings.Join(args, " "), err)
	}
	return nil
}

// useModelServer points the stack at the shared model server of this run's
// image, or at none with a local model server, and starts that server when
// it does not serve. The stack records the server under the server's lock, so
// a concurrent leaveModelServer counts this stack as a user. The image pull
// runs before the lock, so a slow download does not block other stacks.
func (s *Stack) useModelServer(ctx context.Context, p Provider, st *State, opts Options) error {
	project, req, healthy := "", PortRequest{}, false
	if !opts.LocalModelServer {
		project, req, healthy = p.ModelServer()
	}
	if st.ModelServer != project {
		if err := s.leaveModelServer(ctx, st, ComposeDownProject, opts.LockWait); err != nil {
			return err
		}
	}
	if project == "" {
		delete(st.Ports, docker.InferenceModelServer.Ports[0].ComposeVar)
		return s.WriteState(st)
	}
	if !healthy {
		if err := p.PullModelServer(ctx); err != nil {
			return err
		}
	}
	dir := modelServerDir(s.Registry, project)
	release, err := (&Stack{StateDir: dir}).Lock(ctx, "model server lifecycle", opts.LockWait)
	if err != nil {
		return err
	}
	defer release()
	// Another stack can start or stop the server until this lock is held.
	_, req, healthy = p.ModelServer()
	running := req.Fixed > 0
	// The server owns its leased port while stacks use it, because their
	// running services call that port. It moves only when it has no users.
	req.Running = true
	if !running {
		users, err := modelServerUsers(s.Registry, project, s.StateDir)
		if err != nil {
			return err
		}
		leases, err := s.Registry.Leases()
		if err != nil {
			return err
		}
		for _, lease := range leases {
			if len(users) > 0 && lease.Root == dir && lease.Name == req.Name {
				req.Fixed = lease.Port
			}
		}
	}
	ports, err := s.Registry.LeaseFor(dir, dir, []PortRequest{req})
	if err != nil {
		return err
	}
	st.ModelServer = project
	st.Ports[req.Name] = ports[req.Name]
	if err := s.WriteState(st); err != nil || healthy {
		return err
	}
	return p.ModelServerUp(ctx, project, ports[req.Name], running)
}

// leaveModelServer stops the stack's shared model server when no other stack
// with running containers uses it, and then removes the stack's record. A
// stack that only stopped its application keeps its containers, so it keeps
// the server. The record stays until this succeeds, so a retry finds it.
func (s *Stack) leaveModelServer(ctx context.Context, st *State, down ComposeDownFunc, wait time.Duration) error {
	project := st.ModelServer
	if project == "" {
		return nil
	}
	dir := modelServerDir(s.Registry, project)
	release, err := (&Stack{StateDir: dir}).Lock(ctx, "model server lifecycle", wait)
	if err != nil {
		return err
	}
	defer release()
	users, err := modelServerUsers(s.Registry, project, s.StateDir)
	if err != nil {
		return err
	}
	if len(users) == 0 {
		if err := down(ctx, project, false); err != nil {
			return err
		}
		if err := s.Registry.Release(dir); err != nil {
			return err
		}
	}
	st.ModelServer = ""
	return s.WriteState(st)
}

// modelServerUsers lists the projects of the stacks, other than the one in
// exceptStateDir, that record the shared model server project and whose
// containers run. Like `ods stack ls`, it skips a record it cannot read.
func modelServerUsers(registry *Registry, project, exceptStateDir string) ([]string, error) {
	owners, err := readOwners(registry)
	if err != nil {
		return nil, err
	}
	var users []string
	for _, owner := range owners {
		err := owner.Err
		if err == nil && owner.StateDir == exceptStateDir {
			continue
		}
		var user *State
		if err == nil {
			user, err = (&Stack{StateDir: owner.StateDir}).ReadState()
		}
		if err != nil {
			log.Warnf("Skipping a stack record while checking the users of %s: %v", project, err)
			continue
		}
		if user == nil || user.ModelServer != project {
			continue
		}
		running, err := projectContainersRunning(user.Project)
		if err != nil {
			return nil, err
		}
		if running {
			users = append(users, user.Project)
		}
	}
	return users, nil
}
