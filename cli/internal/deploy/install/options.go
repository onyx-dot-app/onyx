// Package install orchestrates the deploy lifecycle: install, upgrade, stop,
// status and uninstall of a docker compose Onyx deployment. It is the Go
// replacement for deployment/docker_compose/install.sh.
package install

import (
	"fmt"
	"io"

	"github.com/onyx-dot-app/onyx/cli/internal/deploy/dockercmd"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/paths"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/prompt"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/release"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/state"
	"github.com/onyx-dot-app/onyx/cli/internal/deploy/ui"
	"github.com/onyx-dot-app/onyx/cli/internal/iostreams"
)

// Options carries the flags shared across the deploy verbs. Flag names match
// install.sh so bootstrap passthrough keeps working.
type Options struct {
	Tag string
	Dir string
	// Project overrides the docker compose project name (default: the one
	// recorded in the manifest, else "onyx").
	Project string

	Lite bool
	// Standard selects standard mode. On a lite deployment it switches to
	// standard.
	Standard bool
	// IncludeSandbox stacks docker-compose.sandbox.yml: chat sandboxes run
	// as Docker containers.
	IncludeSandbox bool
	// SandboxDockerRuntime sets SANDBOX_DOCKER_RUNTIME (for example runsc).
	SandboxDockerRuntime string
	Prod                 bool
	Dev                  bool
	Local                bool
	Offline              bool
	NoPrompt             bool
	DryRun               bool
	Verbose              bool
	NoWait               bool
	Force                bool
	// AllowDowngrade proceeds when the target version is older than the
	// installed one. Deliberately separate from Force: a scripted rollback
	// must not also have to opt into overwriting hand-edited files.
	AllowDowngrade bool
}

// Deps carries the injectable collaborators (fakes in tests).
type Deps struct {
	IOS        *iostreams.IOStreams
	Runner     dockercmd.Runner
	Release    *release.Client
	CLIVersion string
	// Fancy enables the Bubble Tea prompts and live progress. Off in tests
	// and whenever a real TTY isn't driving the run.
	Fancy bool
}

// NewDeps wires production dependencies.
func NewDeps(ios *iostreams.IOStreams, cliVersion string) Deps {
	ui.DetectBackground(ios)
	return Deps{
		IOS:        ios,
		Runner:     dockercmd.ExecRunner{},
		Release:    release.NewClient(),
		CLIVersion: cliVersion,
		Fancy:      ui.Enabled(ios),
	}
}

type installer struct {
	deps    Deps
	opts    Options
	prompt  *prompt.Prompter
	docker  *dockercmd.Docker
	compose *dockercmd.Compose

	root         paths.InstallRoot
	project      string
	wiz          *ui.Wizard
	cancel       func()
	observedPort int

	paint         ui.Painter
	lite          bool
	sandbox       bool
	prod          bool
	dev           bool
	rootless      bool
	wasLite       bool
	forceRecreate bool
	removeOrphans bool
}

func newInstaller(deps Deps, opts Options) *installer {
	return &installer{
		deps:   deps,
		opts:   opts,
		prompt: prompt.New(deps.IOS, opts.NoPrompt),
		docker: dockercmd.NewDocker(deps.Runner),
		paint:  ui.NewPainter(deps.IOS),
	}
}

func (in *installer) successf(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("ok", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, in.paint.Ok("✓ ")+format+"\n", args...)
}

func (in *installer) infof(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, in.paint.Dim("ℹ ")+format+"\n", args...)
}

func (in *installer) warnf(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("warn", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, in.paint.Warn("⚠ ")+format+"\n", args...)
}

func (in *installer) errorf(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("err", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.ErrOut, in.paint.Err("✗ ")+format+"\n", args...)
}

func (in *installer) failf(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("err", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, in.paint.Err("✗ ")+format+"\n", args...)
}

func (in *installer) resolveProject(manifest *state.Manifest) {
	switch {
	case in.opts.Project != "":
		in.project = in.opts.Project
	case manifest != nil && manifest.Project != "":
		in.project = manifest.Project
	default:
		in.project = dockercmd.DefaultProjectName
	}
	if in.compose != nil {
		in.compose.Project = in.project
	}
}

func (in *installer) projectName() string {
	if in.project != "" {
		return in.project
	}
	return dockercmd.DefaultProjectName
}

func (in *installer) resolveProjectFromDisk() {
	manifest, err := state.Load(in.root.Dir)
	if err != nil {
		in.warnf("%v", err)
	}
	in.resolveProject(manifest)
}

func (in *installer) modeName() string {
	switch {
	case in.prod:
		return string(state.ModeProd)
	case in.lite:
		return string(state.ModeLite)
	}
	return string(state.ModeStandard)
}

// localFiles reports whether config files come from disk and the embedded
// copies rather than GitHub. --offline implies it: a run that promises to
// touch no network cannot go and fetch them.
func (in *installer) localFiles() bool {
	return in.opts.Local || in.opts.Offline
}

func (in *installer) dirArg() string {
	if in.opts.Dir == "" {
		return ""
	}
	return fmt.Sprintf(" --dir %q", in.opts.Dir)
}

func (in *installer) plainf(format string, args ...any) {
	if in.wiz != nil {
		in.wiz.Note("", fmt.Sprintf(format, args...))
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, format+"\n", args...)
}

func (in *installer) cmdf(format string, args ...any) {
	in.plainf("  %s", ui.Accent(fmt.Sprintf(format, args...)))
}

func (in *installer) fancy() bool {
	return in.deps.Fancy && !in.opts.NoPrompt && !in.opts.Verbose
}

// selectOne asks a single choice: arrow-key select when fancy, a numbered
// line prompt otherwise, the default when non-interactive.
func (in *installer) selectOne(title string, options []ui.Option, defaultIdx int) (int, error) {
	if in.prompt.AssumeDefaults {
		return defaultIdx, nil
	}
	if in.wiz != nil {
		return in.wiz.Select(title, options, defaultIdx)
	}
	in.infof("%s", title)
	for i, o := range options {
		marker := " "
		if i == defaultIdx {
			marker = "*"
		}
		in.plainf("  %s %d) %s%s", marker, i+1, o.Label, map[bool]string{true: " — " + o.Hint, false: ""}[o.Hint != ""])
	}
	answer, err := in.prompt.Ask(fmt.Sprintf("Choose an option [default: %d]: ", defaultIdx+1), fmt.Sprintf("%d", defaultIdx+1))
	if err != nil {
		return 0, err
	}
	for i := range options {
		if answer == fmt.Sprintf("%d", i+1) {
			return i, nil
		}
	}
	return defaultIdx, nil
}

func (in *installer) askString(title, defaultVal string) (string, error) {
	if in.prompt.AssumeDefaults {
		return defaultVal, nil
	}
	if in.wiz != nil {
		return in.wiz.Input(title, defaultVal)
	}
	return in.prompt.Ask(fmt.Sprintf("%s [default: %s]: ", title, defaultVal), defaultVal)
}

func (in *installer) confirmYN(question string, defaultYes bool) (bool, error) {
	if in.prompt.AssumeDefaults {
		return defaultYes, nil
	}
	if in.wiz != nil {
		def := 1
		if defaultYes {
			def = 0
		}
		idx, err := in.wiz.Select(question, []ui.Option{{Label: "Yes"}, {Label: "No"}}, def)
		return idx == 0, err
	}
	hint := " (y/N) "
	if defaultYes {
		hint = " (Y/n) "
	}
	return in.prompt.Confirm(question+hint, defaultYes)
}

func (in *installer) phase(title string) {
	if in.wiz != nil {
		return
	}
	fmt.Fprintf(in.deps.IOS.Out, "\n— %s —\n", title)
}

func (in *installer) suspend(fn func() error) error {
	if in.wiz != nil {
		return in.wiz.Suspend(fn)
	}
	return fn()
}

func (in *installer) runTask(label string, fn func(progress io.Writer) error) error {
	if in.wiz == nil || in.opts.Verbose {
		in.infof("%s...", label)
		return fn(in.deps.IOS.Out)
	}
	in.wiz.TaskStart(label)
	err := fn(io.Discard)
	in.wiz.TaskDone(err == nil)
	return err
}
