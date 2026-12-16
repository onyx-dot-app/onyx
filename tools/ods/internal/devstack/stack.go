// Package devstack runs local Onyx shared, isolated, and frontend stacks: it leases
// host ports, starts the application services as managed process groups,
// keeps their state in the worktree's git metadata, and reconciles a partial
// start on the next run.
package devstack

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/docker"
)

const (
	stateFileName = "state.json"
	lockFileName  = "lock"
	logsDirName   = "logs"

	// SchemaVersion is bumped when State changes shape.
	SchemaVersion = 1
)

// Phases of a stack, as recorded in State.Phase.
const (
	PhasePreparing = "preparing"
	PhaseInfra     = "infra"
	PhaseMigrating = "migrating"
	PhaseStarting  = "starting"
	PhaseReady     = "ready"
	PhaseDegraded  = "degraded"
	PhaseStopped   = "stopped"
	PhaseFailed    = "failed"
)

// Mode selects infrastructure and process ownership.
type Mode string

const (
	Shared   Mode = "shared"
	Isolated Mode = "isolated"
	Frontend Mode = "frontend"
	// OwnData runs the application of one checkout on the shared servers,
	// with its own database, index names, object-store bucket and Redis
	// databases.
	OwnData Mode = "own-data"
	// SharedModelServer marks the inventory row of a model server project
	// that stacks share. It is not a mode of a worktree stack.
	SharedModelServer Mode = "model-server"
	// SharedServers marks the inventory row of the servers project that
	// own-data stacks share. It is not a mode of a worktree stack.
	SharedServers Mode = "servers"
)

// dataProjectName matches a project that can name a database, an index
// prefix and an object-store bucket. Without '_', the database name, which
// replaces '-' with '_', is unique for each project.
var dataProjectName = regexp.MustCompile(`^[a-z][a-z0-9-]{1,61}[a-z0-9]$`)

// Stack identifies a checkout and its selected lifecycle state.
type Stack struct {
	// Root is the worktree root with symlinks resolved.
	Root string
	// StateDir holds state, locks, and logs in shared or worktree Git metadata.
	StateDir string
	// Project is the Docker Compose project name.
	Project         string
	Mode            Mode
	ProjectExplicit bool
	// Registry holds the host-wide port leases.
	Registry *Registry
}

// Open resolves the selected mode and retains its saved project unless overridden.
func Open(dir, project string, mode Mode) (*Stack, error) {
	if mode != Shared && mode != Isolated && mode != Frontend && mode != OwnData {
		return nil, fmt.Errorf("unknown stack mode %q", mode)
	}
	root, err := gitOutput(dir, "rev-parse", "--show-toplevel")
	if err != nil {
		return nil, fmt.Errorf("%s is not inside a git worktree: %w", dir, err)
	}
	if root, err = filepath.EvalSymlinks(root); err != nil {
		return nil, err
	}
	commonDir, err := gitOutput(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return nil, err
	}
	commonDir, err = filepath.EvalSymlinks(commonDir)
	if err != nil {
		return nil, err
	}
	stateDir := filepath.Join(commonDir, "ods-stack-shared")
	projectRoot := filepath.Dir(commonDir)
	if mode != Shared {
		stateDir, err = gitOutput(root, "rev-parse", "--path-format=absolute", "--git-path", "ods-stack")
		if err != nil {
			return nil, err
		}
		projectRoot = root
		switch mode {
		case Frontend:
			stateDir += "-frontend"
		case OwnData:
			stateDir += "-own-data"
		}
	}
	s := &Stack{Root: root, StateDir: stateDir, Mode: mode, ProjectExplicit: project != ""}
	st, err := s.ReadState()
	if err != nil {
		return nil, err
	}
	if project == "" {
		switch {
		case st != nil && st.Project != "":
			project = st.Project
		case mode == OwnData:
			// The prefix keeps the project apart from the isolated project
			// of the same worktree. The hash comes first, so the names stay
			// unique when a tool shortens them, as the integration tests do
			// for their database templates.
			name := ProjectName(projectRoot)
			project = "data-" + name[len(name)-8:] + "-" + strings.TrimRight(name[:len(name)-9], "-_")
		default:
			project = ProjectName(projectRoot)
		}
	}
	s.Project = docker.NormalizeProjectName(project)
	if mode == OwnData {
		s.Project = strings.ReplaceAll(s.Project, "_", "-")
		if !dataProjectName.MatchString(s.Project) {
			return nil, fmt.Errorf("project %q cannot name own data: use 3 to 63 lowercase letters, digits or '-', starting with a letter and ending with a letter or digit", s.Project)
		}
		// These databases exist on every Postgres server, and new databases
		// copy template1.
		if slices.Contains([]string{"postgres", "template0", "template1"}, s.Project) {
			return nil, fmt.Errorf("project %q names a built-in Postgres database; select another project", s.Project)
		}
	}
	if s.Project == ServersProject || strings.HasPrefix(s.Project, modelServerProjectPrefix) {
		return nil, fmt.Errorf("project %q names a project that stacks share; select another project", s.Project)
	}
	return s, nil
}

// ProjectName derives a Compose project name that is unique per worktree
// path: the normalized directory name plus a short hash of the full path.
func ProjectName(root string) string {
	var b strings.Builder
	// Compose accepts lowercase ASCII letters, digits, '-' and '_' only.
	for _, r := range strings.ToLower(filepath.Base(root)) {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') || r == '-' || r == '_' {
			b.WriteRune(r)
		}
	}
	name := strings.Trim(b.String(), "-_")
	if name == "" {
		name = "onyx"
	}
	if len(name) > 40 {
		name = name[:40]
	}
	sum := sha256.Sum256([]byte(root))
	return name + "-" + hex.EncodeToString(sum[:])[:8]
}

func gitOutput(dir string, args ...string) (string, error) {
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	out, err := cmd.Output()
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(out)), nil
}

// State is the persisted record of a stack.
type State struct {
	SettleTime    time.Duration   `json:"settle_time,omitempty"`
	SchemaVersion int             `json:"schema_version"`
	Root          string          `json:"root"`
	Project       string          `json:"project"`
	Profile       string          `json:"profile"`
	Phase         string          `json:"phase"`
	Ports         map[string]int  `json:"ports"`
	Services      []ServiceRecord `json:"services"`
	Errors        []string        `json:"errors,omitempty"`
	// ModelServer is the Compose project of the shared model server that the
	// stack's services use, or "" when the stack uses none.
	ModelServer string `json:"model_server,omitempty"`
	// Servers is the Compose project of the shared servers that hold the
	// data of an own-data stack, or "" when the stack runs its own
	// containers or is down.
	Servers string `json:"servers,omitempty"`
	// RedisDB is the first of the three Redis databases of an own-data
	// stack on the shared servers.
	RedisDB   int               `json:"redis_db,omitempty"`
	UpdatedAt time.Time         `json:"updated_at"`
	Extra     map[string]string `json:"extra,omitempty"`
}

// dataEnv names the data of an own-data stack on the shared servers, or is
// nil when the stack has none there.
func (st *State) dataEnv() map[string]string {
	if st.Servers == "" || st.RedisDB < redisFirstDB {
		return nil
	}
	return ownDataEnv(st.Project, st.RedisDB)
}

// infraProject is the Compose project whose containers serve the stack.
func (st *State) infraProject() string {
	if st.Servers != "" {
		return st.Servers
	}
	return st.Project
}

// ReadState returns the persisted state, or nil when the stack has none.
func (s *Stack) ReadState() (*State, error) {
	data, err := os.ReadFile(filepath.Join(s.StateDir, stateFileName))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var st State
	if err := json.Unmarshal(data, &st); err != nil {
		return nil, fmt.Errorf("parse %s: %w", filepath.Join(s.StateDir, stateFileName), err)
	}
	if st.Project != "" {
		st.Project = docker.NormalizeProjectName(st.Project)
	}
	return &st, nil
}

// WriteState persists st atomically.
func (s *Stack) WriteState(st *State) error {
	st.SchemaVersion = SchemaVersion
	if st.Root == "" {
		st.Root = s.Root
	}
	st.Project = s.Project
	st.UpdatedAt = time.Now().UTC()
	if st.Ports == nil {
		st.Ports = map[string]int{}
	}
	if err := os.MkdirAll(s.StateDir, 0o755); err != nil {
		return err
	}
	data, err := json.MarshalIndent(st, "", "  ")
	if err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(s.StateDir, stateFileName), append(data, '\n'), 0o644)
}

// LogDir is where service logs are written.
func (s *Stack) LogDir() string {
	return filepath.Join(s.StateDir, logsDirName)
}

func writeFileAtomic(path string, data []byte, perm os.FileMode) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".tmp-*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	defer func() { _ = os.Remove(tmpName) }()
	_, writeErr := tmp.Write(data)
	closeErr := tmp.Close()
	if err := errors.Join(writeErr, closeErr); err != nil {
		return err
	}
	if err := os.Chmod(tmpName, perm); err != nil {
		return err
	}
	return os.Rename(tmpName, path)
}
