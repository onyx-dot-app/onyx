// Package testsuite maps a suite name or a file path onto the test suite that
// owns it. The repo holds several suites, each with its own working directory
// and test runner; this package holds the routing table and the pure logic
// that picks an entry from it.
package testsuite

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
)

// ErrNoArgs is returned when no suite or path was given.
var ErrNoArgs = errors.New("no suite or path given")

// Suite describes one test suite and how to run it.
type Suite struct {
	// Name is the canonical name accepted on the command line.
	Name string
	// Aliases are alternate names accepted on the command line.
	Aliases []string
	// Dir is the suite's directory, relative to the git root. It is the
	// working directory for the test runner and the prefix used to infer the
	// suite from a path.
	Dir string
	// DefaultArgs are passed to the runner before any user arguments, so a
	// user argument for the same option still wins.
	DefaultArgs []string
	// Short is the one-line description shown in help output.
	Short string
}

var suites = []Suite{
	{
		Name: "ods",
		Dir:  "tools/ods",
		// -race matches pr-golang-tests.yml, which runs every Go module.
		DefaultArgs: []string{"-race"},
		Short:       "Tests for this tool",
	},
	{
		Name:        "cli",
		Dir:         "cli",
		DefaultArgs: []string{"-race"},
		Short:       "Onyx CLI tests",
	},
	{
		Name:        "terraform",
		Aliases:     []string{"tf"},
		Dir:         "terraform-provider-onyx",
		DefaultArgs: []string{"-race"},
		Short:       "Terraform provider tests",
	},
	{
		Name:        "microvm",
		Dir:         "microvm",
		DefaultArgs: []string{"-race"},
		Short:       "Craft Firecracker micro-VM tests",
	},
}

// All returns every suite, in help order.
func All() []Suite {
	out := make([]Suite, len(suites))
	for i, s := range suites {
		s.Aliases = slices.Clone(s.Aliases)
		s.DefaultArgs = slices.Clone(s.DefaultArgs)
		out[i] = s
	}
	return out
}

// Names returns every accepted suite name, without aliases, in help order.
func Names() []string {
	names := make([]string, 0, len(suites))
	for i := range suites {
		names = append(names, suites[i].Name)
	}
	return names
}

func byName(name string) *Suite {
	for i := range suites {
		if suites[i].Name == name {
			return &suites[i]
		}
		for _, alias := range suites[i].Aliases {
			if alias == name {
				return &suites[i]
			}
		}
	}
	return nil
}

// Resolve picks the suite for args. The first argument is either a suite name,
// an alias, or a path inside a suite. Paths are rewritten relative to the
// suite's working directory, which is where the runner is started, and the
// remaining arguments pass through untouched.
//
// root is the git root. cwd is the caller's working directory, so that a path
// typed relative to it (for example inside tools/ods/) resolves correctly.
func Resolve(root, cwd string, args []string) (*Suite, []string, error) {
	if len(args) == 0 {
		return nil, nil, ErrNoArgs
	}

	first := args[0]

	if suite := byName(first); suite != nil {
		return suite, relocate(root, cwd, suite, args[1:]), nil
	}

	repoPath, ok := repoRelative(root, cwd, first)
	if !ok {
		return nil, nil, fmt.Errorf("%q is neither a suite name nor an existing path (suites: %s)",
			first, strings.Join(Names(), ", "))
	}

	suite := suiteForPath(repoPath)
	if suite == nil {
		return nil, nil, fmt.Errorf("no test suite covers %q (suites: %s)",
			first, strings.Join(Names(), ", "))
	}

	target, err := filepath.Rel(suite.Dir, repoPath)
	if err != nil {
		return nil, nil, fmt.Errorf("failed to place %q inside %s: %w", first, suite.Dir, err)
	}

	rest := relocate(root, cwd, suite, args[1:])
	return suite, append(runnerTarget(root, suite, path(target)), rest...), nil
}

func runnerTarget(root string, suite *Suite, rel string) []string {
	file := stripNodeID(rel)
	pkg := goPackage(root, suite, file)
	if name := strings.TrimPrefix(rel[len(file):], "::"); name != "" {
		return []string{pkg, "-run", "^" + name + "$"}
	}
	return []string{pkg}
}

func goPackage(root string, suite *Suite, rel string) string {
	if info, err := os.Stat(filepath.Join(root, suite.Dir, rel)); err == nil && !info.IsDir() {
		rel = filepath.Dir(rel)
	}
	if rel == "." || rel == "" {
		return "./..."
	}
	return "./" + path(rel)
}

// HasTarget reports whether args already name a test target. It takes the
// suite-relative arguments returned by Resolve, where a target always carries a
// path separator or a node id.
//
// Callers need this because a runner given no target may cover less than the
// whole suite, so a bare run needs the suite's catch-all target — but only
// when the caller has not already picked one.
func HasTarget(args []string) bool {
	for _, arg := range args {
		if looksLikePath(arg) {
			return true
		}
	}
	return false
}

func relocate(root, cwd string, suite *Suite, args []string) []string {
	out := make([]string, 0, len(args))
	for _, arg := range args {
		out = append(out, relocateArg(root, cwd, suite, arg)...)
	}
	return out
}

func relocateArg(root, cwd string, suite *Suite, arg string) []string {
	if !looksLikePath(arg) {
		return []string{arg}
	}
	repoPath, ok := repoRelative(root, cwd, arg)
	if !ok {
		if rel, ok := suiteRelative(root, suite, arg); ok {
			return runnerTarget(root, suite, rel)
		}
		return []string{arg}
	}
	if !underPrefix(stripNodeID(repoPath), suite.Dir) {
		return []string{arg}
	}
	rel, err := filepath.Rel(suite.Dir, repoPath)
	if err != nil {
		return []string{arg}
	}
	return runnerTarget(root, suite, path(rel))
}

func suiteRelative(root string, suite *Suite, arg string) (string, bool) {
	filePart := stripNodeID(arg)
	if filePart == "" || filepath.IsAbs(filePart) {
		return "", false
	}
	if _, err := os.Stat(filepath.Join(root, suite.Dir, filePart)); err != nil {
		return "", false
	}
	return path(filePart) + arg[len(filePart):], true
}

func suiteForPath(repoPath string) *Suite {
	matches := make([]*Suite, 0, 2)
	for i := range suites {
		if underPrefix(repoPath, suites[i].Dir) {
			matches = append(matches, &suites[i])
		}
	}
	if len(matches) == 0 {
		return nil
	}
	sort.SliceStable(matches, func(a, b int) bool {
		return len(matches[a].Dir) > len(matches[b].Dir)
	})
	return matches[0]
}

func underPrefix(repoPath, prefix string) bool {
	return repoPath == prefix || strings.HasPrefix(repoPath, prefix+"/")
}

func repoRelative(root, cwd, arg string) (string, bool) {
	filePart := stripNodeID(arg)
	if filePart == "" {
		return "", false
	}

	candidates := []string{}
	if filepath.IsAbs(filePart) {
		candidates = append(candidates, filePart)
	} else {
		candidates = append(candidates,
			filepath.Join(cwd, filePart),
			filepath.Join(root, filePart),
		)
	}

	for _, candidate := range candidates {
		if _, err := os.Stat(candidate); err != nil {
			continue
		}
		rel, err := filepath.Rel(root, candidate)
		if err != nil || strings.HasPrefix(rel, "..") {
			continue
		}
		rel = path(rel) + arg[len(filePart):]
		return rel, true
	}
	return "", false
}

func looksLikePath(arg string) bool {
	if strings.HasPrefix(arg, "-") {
		return false
	}
	return strings.ContainsAny(arg, `/\`) || strings.Contains(arg, "::")
}

func stripNodeID(arg string) string {
	if idx := strings.Index(arg, "::"); idx >= 0 {
		return arg[:idx]
	}
	return arg
}

func path(segments ...string) string {
	joined := filepath.Join(segments...)
	return filepath.ToSlash(joined)
}
