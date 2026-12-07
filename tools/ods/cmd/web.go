package cmd

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/charlievieth/fastwalk"
	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
)

type webPackageJSON struct {
	Scripts map[string]string `json:"scripts"`
}

// NewWebCommand creates a command that runs bun scripts from the web directory.
func NewWebCommand() *cobra.Command {
	cmd := &cobra.Command{
		Use:   "web <script> [args...]",
		Short: "Run the frontend or web/package.json scripts",
		Long:  webHelpDescription(),
		Args:  cobra.MinimumNArgs(1),
		ValidArgsFunction: func(cmd *cobra.Command, args []string, toComplete string) ([]string, cobra.ShellCompDirective) {
			if len(args) > 0 {
				return nil, cobra.ShellCompDirectiveNoFileComp
			}
			return webScriptNames(), cobra.ShellCompDirectiveNoFileComp
		},
		Run: func(cmd *cobra.Command, args []string) {
			if args[0] == "dev" && (slices.Contains(args[1:], "--help") || slices.Contains(args[1:], "-h")) {
				_ = cmd.Help()
				return
			}
			runWebScript(args)
		},
	}
	cmd.Flags().SetInterspersed(false)

	return cmd
}

func runWebScript(args []string) {
	if args[0] == "dev" {
		if err := runWebDev(args[1:]); err != nil {
			exitBackendService(err)
		}
		return
	}
	webDir, err := webDir()
	if err != nil {
		log.Fatalf("Failed to find web directory: %v", err)
	}

	prepareWebDir(webDir)

	scriptName := args[0]
	scriptArgs := args[1:]
	if len(scriptArgs) > 0 && scriptArgs[0] == "--" {
		scriptArgs = scriptArgs[1:]
	}

	bunArgs := []string{"run", scriptName}
	if len(scriptArgs) > 0 {
		bunArgs = append(bunArgs, "--")
		bunArgs = append(bunArgs, scriptArgs...)
	}
	log.Debugf("Running in %s: bun %v", webDir, bunArgs)

	webCmd := exec.Command("bun", bunArgs...)
	webCmd.Dir = webDir
	webCmd.Stdout = os.Stdout
	webCmd.Stderr = os.Stderr
	webCmd.Stdin = os.Stdin

	if err := webCmd.Run(); err != nil {
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) {
			if code := exitErr.ExitCode(); code != -1 {
				os.Exit(code)
			}
		}
		log.Fatalf("Failed to run bun: %v", err)
	}
}

func prepareWebDir(webDir string) {
	if err := prepareWebDirOutput(webDir, os.Stdout); err != nil {
		log.Fatal(err)
	}
}

func prepareWebDirOutput(webDir string, output io.Writer) error {
	return prepareWebDirOutputContext(context.Background(), webDir, output)
}

func prepareWebDirOutputContext(ctx context.Context, webDir string, output io.Writer) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if needsInstall, reason := nodeModulesNeedsInstall(webDir); needsInstall {
		log.Infof("%s, running bun install --frozen-lockfile...", reason)
		installCmd := exec.CommandContext(ctx, "bun", "install", "--frozen-lockfile")
		installCmd.Dir = webDir
		installCmd.Stdout = output
		installCmd.Stderr = os.Stderr
		installCmd.Stdin = os.Stdin
		if err := installCmd.Run(); err != nil {
			return fmt.Errorf("bun install --frozen-lockfile in %s: %w", webDir, err)
		}
		writeLockStamp(webDir)
	}

	return ensureWorkspaceLibsBuilt(ctx, webDir, output)
}

const lockStampName = ".ods-bun-lock-sha256"

func nodeModulesNeedsInstall(webDir string) (bool, string) {
	nodeModules := filepath.Join(webDir, "node_modules")
	entries, err := os.ReadDir(nodeModules)
	if errors.Is(err, os.ErrNotExist) {
		return true, "node_modules not found"
	}
	if err != nil {
		return true, fmt.Sprintf("could not read node_modules (%v)", err)
	}
	if len(entries) == 0 {
		return true, "node_modules is empty"
	}

	lockHash, err := fileSHA256(filepath.Join(webDir, "bun.lock"))
	if err != nil {
		return false, ""
	}
	stamp, err := os.ReadFile(filepath.Join(nodeModules, lockStampName))
	if err != nil || strings.TrimSpace(string(stamp)) != lockHash {
		return true, "node_modules is stale (bun.lock changed since last install)"
	}
	return false, ""
}

func writeLockStamp(webDir string) {
	lockHash, err := fileSHA256(filepath.Join(webDir, "bun.lock"))
	if err != nil {
		return
	}
	nodeModules := filepath.Join(webDir, "node_modules")
	stampPath := filepath.Join(nodeModules, lockStampName)
	tmp, err := os.CreateTemp(nodeModules, lockStampName+".tmp-*")
	if err != nil {
		log.Debugf("Failed to create stamp temp file in %s: %v", nodeModules, err)
		return
	}
	_, writeErr := tmp.WriteString(lockHash + "\n")
	chmodErr := tmp.Chmod(0o644)
	closeErr := tmp.Close()
	if writeErr != nil || chmodErr != nil || closeErr != nil {
		_ = os.Remove(tmp.Name())
		log.Debugf("Failed to write stamp temp file %s: %v/%v/%v", tmp.Name(), writeErr, chmodErr, closeErr)
		return
	}
	if err := os.Rename(tmp.Name(), stampPath); err != nil {
		_ = os.Remove(tmp.Name())
		log.Debugf("Failed to replace %s: %v", stampPath, err)
	}
}

func fileSHA256(path string) (string, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:]), nil
}

var webLibPackages = []string{"lib/shared", "lib/opal"}

func ensureWorkspaceLibsBuilt(ctx context.Context, webDir string, output io.Writer) error {
	for _, rel := range webLibPackages {
		if err := ctx.Err(); err != nil {
			return err
		}
		pkgDir := filepath.Join(webDir, rel)
		needsBuild, reason := libNeedsBuild(pkgDir)
		if !needsBuild {
			continue
		}
		log.Infof("web/%s %s, running bun run build...", rel, reason)
		buildCmd := exec.CommandContext(ctx, "bun", "run", "build")
		buildCmd.Dir = pkgDir
		buildCmd.Stdout = output
		buildCmd.Stderr = os.Stderr
		if err := buildCmd.Run(); err != nil {
			return fmt.Errorf("build web/%s: %w", rel, err)
		}
	}
	return ctx.Err()
}

func libNeedsBuild(pkgDir string) (bool, string) {
	if _, err := os.Stat(pkgDir); err != nil {
		return false, ""
	}
	distNewest, err := newestMtime(filepath.Join(pkgDir, "dist"), nil)
	if errors.Is(err, os.ErrNotExist) {
		return true, "has no dist build"
	}
	if err != nil {
		return true, fmt.Sprintf("dist is unreadable (%v)", err)
	}
	srcNewest, err := newestMtime(pkgDir, map[string]bool{"dist": true, "node_modules": true})
	if err != nil {
		return false, ""
	}
	if srcNewest.After(distNewest) {
		return true, "dist build is older than its sources"
	}
	return false, ""
}

func newestMtime(root string, excludeDirs map[string]bool) (time.Time, error) {
	var newest time.Time
	var mu sync.Mutex
	err := fastwalk.Walk(nil, root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		name := d.Name()
		if path != root && (excludeDirs[name] || strings.HasPrefix(name, ".")) {
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		mu.Lock()
		if info.ModTime().After(newest) {
			newest = info.ModTime()
		}
		mu.Unlock()
		return nil
	})
	return newest, err
}

func webScriptNames() []string {
	scripts, err := loadWebScripts()
	if err != nil {
		return nil
	}

	names := make([]string, 0, len(scripts))
	for name := range scripts {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

func webHelpDescription() string {
	description := `Run the frontend with "ods web dev".
On macOS/Linux, development startup requires a healthy managed API. Ctrl-C stops
a new frontend, or only detaches from an existing matching frontend.
Windows runs it directly in the foreground using the configured API environment.
Development startup does not start infrastructure or run migrations.
Use --project or --isolated before "web" to select infrastructure.

Other scripts run through bun from web/package.json.

Examples:
  ods web dev
  ods web lint
  ods web test --watch`

	scripts := webScriptNames()
	if len(scripts) == 0 {
		return description + "\n\nAvailable scripts: (unable to load)"
	}

	return description + "\n\nAvailable scripts:\n  " + strings.Join(scripts, "\n  ")
}

func loadWebScripts() (map[string]string, error) {
	webDir, err := webDir()
	if err != nil {
		return nil, err
	}

	packageJSONPath := filepath.Join(webDir, "package.json")
	data, err := os.ReadFile(packageJSONPath)
	if err != nil {
		return nil, fmt.Errorf("failed to read %s: %w", packageJSONPath, err)
	}

	var pkg webPackageJSON
	if err := json.Unmarshal(data, &pkg); err != nil {
		return nil, fmt.Errorf("failed to parse %s: %w", packageJSONPath, err)
	}

	if pkg.Scripts == nil {
		return nil, nil
	}

	return pkg.Scripts, nil
}

func webDir() (string, error) {
	root, err := paths.GitRoot()
	if err != nil {
		return "", err
	}
	return filepath.Join(root, "web"), nil
}
