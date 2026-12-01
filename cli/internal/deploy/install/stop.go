package install

import (
	"context"
	"path/filepath"

	"github.com/onyx-dot-app/onyx/cli/internal/deploy/deployfiles"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/dockercmd"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/paths"
	"github.com/onyx-dot-app/onyx/cli/internal/exitcodes"
)

// RunStop implements `deploy stop` (install.sh --shutdown): pause the
// containers without removing them.
func RunStop(ctx context.Context, deps Deps, opts Options) error {
	in := newInstaller(deps, opts)
	return in.runStop(ctx)
}

func (in *installer) runStop(ctx context.Context) error {
	root, err := paths.Resolve(in.opts.Dir)
	if err != nil {
		return exitcodes.New(exitcodes.BadRequest, err.Error())
	}
	in.root = root
	if !in.hasComposeFile() {
		in.warnf("No Onyx deployment found at %s. Nothing to shut down.", in.root.Dir)
		return nil
	}
	in.resolveProjectFromDisk()

	if err := in.attachDockerCompose(ctx); err != nil {
		return err
	}

	in.infof("Stopping Onyx containers...")
	// Overlays are auto-detected from disk so users don't need to remember
	// which flags they installed with; HOST_PORT/IMAGE_TAG fall back to safe
	// defaults because compose only needs them to resolve the file, not to
	// stop containers (same pair install.sh uses here).
	cmd := in.compose.Command(in.deploymentDir(), stopFallbackEnv(), in.composeFileNames(true), "stop")
	cmd.Stdout, cmd.Stderr = in.deps.IOS.Out, in.deps.IOS.ErrOut
	if _, err := in.deps.Runner.Run(ctx, cmd); err != nil {
		in.errorf("Failed to stop containers")
		return exitcodes.Newf(exitcodes.General, "docker compose stop failed: %v", err)
	}
	in.stopRetiredCraftProxy(ctx)
	in.successf("Onyx containers stopped (paused)")
	in.plainf("")
	in.infof("Start them again with: %s", in.paint.Accent("onyx-cli deploy install"))
	return nil
}

// attachDockerCompose wires the docker/compose handles for lifecycle verbs
// that must not provision anything (stop/status/uninstall).
func (in *installer) attachDockerCompose(ctx context.Context) error {
	if !dockercmd.Installed() {
		return exitcodes.New(exitcodes.General, "docker not found. Is Docker installed?")
	}
	in.docker.RefreshSudo(ctx)
	if in.docker.UsingSudo() {
		in.infof("Using sudo for docker commands in this run.")
	}
	in.compose = dockercmd.DetectCompose(ctx, in.docker)
	if in.compose == nil {
		return exitcodes.New(exitcodes.General, "Docker Compose not found.\n  Visit: https://docs.docker.com/compose/install/")
	}
	in.compose.Project = in.projectName()
	return nil
}

// stopRetiredCraftProxy stops a sandbox-proxy container that the removed Craft
// overlay left running. A run that removed the overlay can fail before `up`,
// and `compose stop` no longer knows that service. With the sandbox overlay on
// disk, Compose stopped the container as that overlay's own service.
func (in *installer) stopRetiredCraftProxy(ctx context.Context) {
	if in.overlayOnDisk(filepath.Base(deployfiles.SandboxOverlay.DestRel)) {
		return
	}
	id, ok := in.runningContainers(ctx)[craftProxyService]
	if !ok {
		return
	}
	if _, err := in.deps.Runner.Run(ctx, in.docker.Command(nil, "stop", id)); err != nil {
		in.warnf("Failed to stop the sandbox-proxy container that Onyx Craft left (%s): %v", id, err)
		return
	}
	in.infof("Stopped the sandbox-proxy container that Onyx Craft left")
}
