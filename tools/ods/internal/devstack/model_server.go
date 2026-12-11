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
// it does not run. The stack records the server under the server's lock, so
// a concurrent leaveModelServer counts this stack as a user. The image pull
// runs before the lock, so a slow download does not block other stacks.
func (s *Stack) useModelServer(ctx context.Context, p Provider, st *State, opts Options) error {
	project, req := "", PortRequest{}
	if !opts.LocalModelServer {
		project, req = p.ModelServer()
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
	if req.Fixed == 0 {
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
	_, req = p.ModelServer()
	ports, err := s.Registry.LeaseFor(dir, dir, []PortRequest{req})
	if err != nil {
		return err
	}
	st.ModelServer = project
	st.Ports[req.Name] = ports[req.Name]
	if err := s.WriteState(st); err != nil || req.Fixed > 0 {
		return err
	}
	return p.ModelServerUp(ctx, project, ports[req.Name])
}

// leaveModelServer removes the stack's shared model server record. It then
// stops that server when no stack with running containers records it. A
// stack that only stopped its application keeps its containers, so it keeps
// the server.
func (s *Stack) leaveModelServer(ctx context.Context, st *State, down ComposeDownFunc, wait time.Duration) error {
	project := st.ModelServer
	if project == "" {
		return nil
	}
	st.ModelServer = ""
	if err := s.WriteState(st); err != nil {
		return err
	}
	dir := modelServerDir(s.Registry, project)
	release, err := (&Stack{StateDir: dir}).Lock(ctx, "model server lifecycle", wait)
	if err != nil {
		return err
	}
	defer release()
	owners, err := readOwners(s.Registry)
	if err != nil {
		return err
	}
	for _, owner := range owners {
		err := owner.Err
		var user *State
		if err == nil {
			user, err = (&Stack{StateDir: owner.StateDir}).ReadState()
		}
		if err != nil {
			// `ods stack ls` also skips an unreadable record.
			log.Warnf("Skipping a stack record while checking the users of %s: %v", project, err)
			continue
		}
		if user == nil || user.ModelServer != project {
			continue
		}
		running, err := projectContainersRunning(user.Project)
		if err != nil || running {
			return err
		}
	}
	if err := down(ctx, project, false); err != nil {
		return err
	}
	return s.Registry.Release(dir)
}
