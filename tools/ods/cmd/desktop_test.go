package cmd

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestRunDesktopScript_installsWebAndDesktopThenRunsNpm(t *testing.T) {
	cases := []struct {
		name string
		args []string
		want []string
	}{
		{"script only", []string{"dev"}, []string{"run", "dev"}},
		{"flags get a separator", []string{"build", "--debug"}, []string{"run", "build", "--", "--debug"}},
		{"separator is not repeated", []string{"build", "--", "--debug"}, []string{"run", "build", "--", "--debug"}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			binDir := devtoolBinDir(t)
			root := devtoolRepo(t)
			webDir := filepath.Join(root, "web")
			desktopDir := filepath.Join(root, "desktop")
			for _, dir := range []string{webDir, desktopDir} {
				if err := os.MkdirAll(dir, 0o755); err != nil {
					t.Fatal(err)
				}
			}
			calls := desktopSharedCallLog(t, binDir, "bun", "npm")

			if err := runDesktopScript(c.args); err != nil {
				t.Fatalf("runDesktopScript failed: %v", err)
			}

			want := []devtoolCall{
				{Dir: webDir, Args: []string{"bun", "install", "--frozen-lockfile"}},
				{Dir: desktopDir, Args: []string{"bun", "install", "--frozen-lockfile"}},
				{Dir: desktopDir, Args: append([]string{"npm"}, c.want...)},
			}
			if got := devtoolCalls(t, calls); !reflect.DeepEqual(got, want) {
				t.Fatalf("expected %q, got %q", want, got)
			}
		})
	}
}

func TestRunDesktopScript_failures(t *testing.T) {
	t.Run("outside a repository", func(t *testing.T) {
		devtoolBinDir(t)
		gitrelChdirOutsideRepo(t)

		err := runDesktopScript([]string{"dev"})

		if err == nil || !strings.HasPrefix(err.Error(), "Failed to find desktop directory: ") {
			t.Fatalf("expected a desktop directory error, got %v", err)
		}
	})

	t.Run("bun install fails", func(t *testing.T) {
		binDir := devtoolBinDir(t)
		root := devtoolRepo(t)
		if err := os.MkdirAll(filepath.Join(root, "web"), 0o755); err != nil {
			t.Fatal(err)
		}
		devtoolFakeTool(t, binDir, "bun", "exit 3")
		npmCalls := devtoolFakeTool(t, binDir, "npm", "")

		err := runDesktopScript([]string{"dev"})

		if err == nil || err.Error() != "Failed to run bun install: exit status 3" {
			t.Fatalf("expected a bun install error, got %v", err)
		}
		if calls := devtoolCalls(t, npmCalls); calls != nil {
			t.Fatalf("expected npm not to run, got %q", calls)
		}
	})
}

func desktopSharedCallLog(t *testing.T, binDir string, tools ...string) string {
	t.Helper()
	calls := filepath.Join(binDir, "shared.calls")
	for _, tool := range tools {
		script := "#!/bin/sh\nprintf '%s\\0' \"$(pwd -P)\" \"$(($# + 1))\" \"${0##*/}\" \"$@\" >> \"${0%/*}/shared.calls\"\n"
		if err := os.WriteFile(filepath.Join(binDir, tool), []byte(script), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	return calls
}
