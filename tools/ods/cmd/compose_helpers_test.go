package cmd

import (
	"bytes"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	log "github.com/sirupsen/logrus"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/devstack"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/gittest"
)

func composeFakeBin(t *testing.T) string {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("the fake tools are shell scripts")
	}
	bin := t.TempDir()
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	return bin
}

func composeFakeTool(t *testing.T, bin, name, body string) {
	t.Helper()
	script := "#!/bin/sh\necho \"$*\" >> \"" + filepath.Join(bin, name+".calls") + "\"\n" + body + "\n"
	if err := os.WriteFile(filepath.Join(bin, name), []byte(script), 0o755); err != nil {
		t.Fatal(err)
	}
}

func composeCalls(t *testing.T, bin, name string) []string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(bin, name+".calls"))
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.TrimSuffix(string(data), "\n"), "\n")
}

func composeRepo(t *testing.T) string {
	t.Helper()
	project, isolated := rootProject, rootIsolated
	rootProject, rootIsolated = "", false
	t.Cleanup(func() { rootProject, rootIsolated = project, isolated })

	t.Setenv("GIT_CONFIG_GLOBAL", filepath.Join(t.TempDir(), "gitconfig"))
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	for _, key := range []string{"GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"} {
		t.Setenv(key, "ods test")
	}
	for _, key := range []string{"GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"} {
		t.Setenv(key, "ods@example.com")
	}

	root := filepath.Join(t.TempDir(), "ods-proj")
	if err := os.MkdirAll(filepath.Join(root, "deployment", "docker_compose"), 0o755); err != nil {
		t.Fatal(err)
	}
	gittest.Git(t, root, "init")
	t.Chdir(root)

	resolved, err := filepath.EvalSymlinks(root)
	if err != nil {
		t.Fatal(err)
	}
	stack, err := devstack.Open(resolved, "ods-proj", devstack.Shared)
	if err != nil {
		t.Fatal(err)
	}
	if err := stack.WriteState(&devstack.State{Phase: devstack.PhaseStopped}); err != nil {
		t.Fatal(err)
	}
	return resolved
}

func composeNoRepo(t *testing.T) {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("GIT_CEILING_DIRECTORIES", filepath.Dir(dir))
	t.Chdir(dir)
}

func composeReadFile(t *testing.T, path string) string {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(data)
}

func composeCaptureLog(t *testing.T) *bytes.Buffer {
	t.Helper()
	restoreLogger(t)
	logger := log.StandardLogger()
	var buf bytes.Buffer
	logger.SetOutput(&buf)
	logger.SetFormatter(&log.TextFormatter{DisableTimestamp: true, DisableQuote: true})
	logger.SetLevel(log.InfoLevel)
	return &buf
}

func composeCapture(t *testing.T, stream **os.File, fn func()) string {
	t.Helper()
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	original := *stream
	*stream = w
	defer func() {
		*stream = original
		_ = w.Close()
		_ = r.Close()
	}()

	done := make(chan string, 1)
	go func() {
		data, _ := io.ReadAll(r)
		done <- string(data)
	}()

	fn()
	*stream = original
	_ = w.Close()
	return <-done
}
