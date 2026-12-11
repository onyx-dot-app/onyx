package files

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

// SessionUsers gives each session its own user, so that the commands and
// files of one session cannot reach those of another.
type SessionUsers struct {
	// FirstUID is the uid of the first session. Each new session directory
	// gets the next uid that the VM boot has not used. The gid of a session
	// user is its uid.
	FirstUID int
	// Browser is the browser user. Non-nil: each session directory has its
	// group (mode 0750), so the browser service can read file chooser
	// uploads, and a downloads directory (mode 2770) that it can write. Nil:
	// session directories are mode 0700.
	Browser *Owner
	// HomesRoot holds the home of each session user, <HomesRoot>/<uid>.
	// Default DefaultHomesRoot.
	HomesRoot string
	// StateFile keeps the next uid across daemon restarts. Empty: memory
	// only, so a restart can give the uid of a deleted session again.
	StateFile string
	// Etc is a directory whose passwd and group files get an entry for each
	// new session user. Empty: no entries.
	Etc string
}

// Session user defaults.
const (
	DefaultFirstSessionUID = 20000
	DefaultHomesRoot       = "/home/onyx/homes"
	// MaxSessionUsers caps the session users of one VM boot.
	MaxSessionUsers = 40000
)

const (
	downloadsDir   = "downloads"
	toolResultsDir = "tool-results"
	downloadsMode  = fs.ModeSetgid | 0o770
)

// SessionUser runs the commands of a session.
type SessionUser struct {
	UID  int
	Name string
	Home string
}

func sessionUserName(uid int) string { return "onyx-" + strconv.Itoa(uid) }

func (s *Store) isSessionUID(uid int) bool {
	su := s.cfg.SessionUsers
	return su != nil && su.InRange(uid)
}

// InRange reports whether id is one of the session uids.
func (su SessionUsers) InRange(id int) bool {
	return id >= su.FirstUID && id < su.FirstUID+MaxSessionUsers
}

// BrowserChat makes the directory of a chat that uses the browser, if it is
// missing, and makes sure that it has its downloads folder.
func (s *Store) BrowserChat(id string) error {
	sr, err := s.openSession(id, true)
	if err != nil {
		return err
	}
	defer func() { _ = sr.Close() }()
	su := s.cfg.SessionUsers
	if su == nil || su.Browser == nil {
		return nil
	}
	o, err := s.sessionOwner(sr)
	if err != nil {
		return err
	}
	if !s.isSessionUID(o.UID) {
		return fmt.Errorf("%w: session %s belongs to uid %d, which is not a session user", ErrInvalid, id, o.UID)
	}
	return s.ensureDownloads(sr, o.UID)
}

// CommandUser returns the user that runs the commands of a session, and
// makes the session directory and the user's home if they are missing. It
// is nil without SessionUsers. It fails for a session directory that no
// session user owns, such as the browser profile.
func (s *Store) CommandUser(id string) (*SessionUser, error) {
	if s.cfg.SessionUsers == nil {
		return nil, nil
	}
	sr, err := s.openSession(id, true)
	if err != nil {
		return nil, err
	}
	o, err := s.sessionOwner(sr)
	_ = sr.Close()
	if err != nil {
		return nil, err
	}
	if !s.isSessionUID(o.UID) {
		return nil, fmt.Errorf("%w: session %s belongs to uid %d, which is not a session user", ErrInvalid, id, o.UID)
	}
	home, err := s.sessionHome(o.UID)
	if err != nil {
		return nil, err
	}
	return &SessionUser{UID: o.UID, Name: sessionUserName(o.UID), Home: home}, nil
}

// sessionOwner is the owner of the files that the daemon makes in an open
// session directory: the directory's user, with the gid of the same number.
// Without SessionUsers it is Config.Owner.
func (s *Store) sessionOwner(sr *os.Root) (*Owner, error) {
	if s.cfg.SessionUsers == nil {
		return s.cfg.Owner, nil
	}
	fi, err := sr.Stat(".")
	if err != nil {
		return nil, err
	}
	uid := s.uidOf(fi)
	return &Owner{UID: uid, GID: uid}, nil
}

func (s *Store) sessionHome(uid int) (string, error) {
	// A second call must not take a home that the first has made but not
	// yet given to its user.
	s.sessionMu.Lock()
	defer s.sessionMu.Unlock()
	homes := s.cfg.SessionUsers.HomesRoot
	r, err := s.openOwnedDir(path.Dir(homes), path.Base(homes), s.mkShared(true))
	if err != nil {
		return "", err
	}
	defer func() { _ = r.Close() }()
	name := strconv.Itoa(uid)
	if err := s.makeDir(r, name, &Owner{UID: uid, GID: uid}, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return "", fsErr(err)
	}
	home := filepath.Join(homes, name)
	// A container restart can reset /etc and keep the sessions.
	if etc := s.cfg.SessionUsers.Etc; etc != "" {
		if err := addAccount(etc, uid, home); err != nil {
			return "", err
		}
	}
	return home, nil
}

// mkSession makes a session directory for a new session user.
func (s *Store) mkSession(base *os.Root, name string) error {
	su := s.cfg.SessionUsers
	uid, err := s.newUID(base)
	if err != nil {
		return err
	}
	o, mode := &Owner{UID: uid, GID: uid}, fs.FileMode(0o700)
	if su.Browser != nil {
		o.GID, mode = su.Browser.GID, 0o750
	}
	if err := s.makeDir(base, name, o, mode); err != nil || su.Browser == nil {
		return err
	}
	sr, err := base.OpenRoot(name)
	if err != nil {
		return err
	}
	defer func() { _ = sr.Close() }()
	return s.ensureDownloads(sr, uid)
}

// ensureDownloads makes the session's downloads directory, or sets the
// owner and mode of the one that is there. A link or a file stays: the
// browser service refuses a downloads path that leaves the session.
func (s *Store) ensureDownloads(sr *os.Root, uid int) error {
	o := &Owner{UID: uid, GID: s.cfg.SessionUsers.Browser.GID}
	err := s.makeDir(sr, downloadsDir, o, downloadsMode)
	if !errors.Is(err, fs.ErrExist) {
		return err
	}
	f, err := sr.OpenFile(downloadsDir, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_DIRECTORY, 0)
	if errors.Is(err, syscall.ELOOP) || errors.Is(err, syscall.ENOTDIR) {
		return nil
	}
	if err != nil {
		return err
	}
	defer func() { _ = f.Close() }()
	return s.setDir(f, downloadsDir, o, downloadsMode)
}

// newUID returns the next session uid. The first call starts above the
// state file and above every session directory that a session user owns,
// so no uid of this VM boot is given twice, also after a daemon restart.
func (s *Store) newUID(sessions *os.Root) (int, error) {
	su := s.cfg.SessionUsers
	s.uidMu.Lock()
	defer s.uidMu.Unlock()
	if s.nextUID == 0 {
		next := su.FirstUID
		if su.StateFile != "" {
			raw, err := os.ReadFile(su.StateFile)
			if err != nil && !errors.Is(err, fs.ErrNotExist) {
				return 0, err
			}
			if n, err := strconv.Atoi(strings.TrimSpace(string(raw))); err == nil {
				next = max(next, n)
			}
		}
		entries, err := fs.ReadDir(sessions.FS(), ".")
		if err != nil {
			return 0, err
		}
		for _, e := range entries {
			if fi, err := sessions.Lstat(e.Name()); err == nil {
				if uid := s.uidOf(fi); s.isSessionUID(uid) {
					next = max(next, uid+1)
				}
			}
		}
		s.nextUID = next
	}
	uid := s.nextUID
	if !s.isSessionUID(uid) {
		return 0, fmt.Errorf("%w: all %d session users of this VM are used", ErrLimit, MaxSessionUsers)
	}
	if su.StateFile != "" {
		if err := writeState(su.StateFile, uid+1); err != nil {
			return 0, err
		}
	}
	s.nextUID = uid + 1
	if su.Etc != "" {
		if err := addAccount(su.Etc, uid, filepath.Join(su.HomesRoot, strconv.Itoa(uid))); err != nil {
			return 0, err
		}
	}
	return uid, nil
}

func writeState(file string, next int) error {
	if err := os.MkdirAll(filepath.Dir(file), 0o700); err != nil {
		return err
	}
	tmp := file + ".tmp"
	if err := os.WriteFile(tmp, []byte(strconv.Itoa(next)+"\n"), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, file)
}

// addAccount adds the missing passwd and group entries of a session user,
// so that programs that look up the current user find one.
func addAccount(etc string, uid int, home string) error {
	name := sessionUserName(uid)
	for _, e := range [][2]string{
		{"passwd", fmt.Sprintf("%s:x:%d:%d::%s:/bin/bash\n", name, uid, uid, home)},
		{"group", fmt.Sprintf("%s:x:%d:\n", name, uid)},
	} {
		raw, err := os.ReadFile(filepath.Join(etc, e[0]))
		if err != nil {
			return err
		}
		if strings.HasPrefix(string(raw), name+":") || strings.Contains(string(raw), "\n"+name+":") {
			continue
		}
		f, err := os.OpenFile(filepath.Join(etc, e[0]), os.O_WRONLY|os.O_APPEND|syscall.O_NOFOLLOW, 0)
		if err != nil {
			return err
		}
		_, err = f.WriteString(e[1])
		if cerr := f.Close(); err == nil {
			err = cerr
		}
		if err != nil {
			return err
		}
	}
	return nil
}

// placer gives the owner of a new file or directory at rel, and the mode of
// a new directory.
type placer func(rel string, dir bool) (*Owner, fs.FileMode, error)

func fixedPlace(o *Owner) placer {
	return func(string, bool) (*Owner, fs.FileMode, error) { return o, 0o755, nil }
}

// onyxPlace places the entries of the onyx root. With SessionUsers,
// tool-results is the daemon's (mode 0711), and tool-results/<session_id>
// belongs to the user of that session (mode 0700), with all in it.
// Everything else belongs to Config.Owner, as without SessionUsers.
func (s *Store) onyxPlace() placer {
	return func(rel string, dir bool) (*Owner, fs.FileMode, error) {
		parts := strings.SplitN(rel, "/", 3)
		if s.cfg.SessionUsers == nil || parts[0] != toolResultsDir {
			return s.cfg.Owner, 0o755, nil
		}
		if len(parts) == 1 || len(parts) == 2 && !dir {
			return nil, 0o711, nil
		}
		// From the session, which is complete once open: tool-results/<id>
		// can still be on its way to its owner in another call.
		sr, err := s.openSession(parts[1], true)
		if err != nil {
			return nil, 0, err
		}
		defer func() { _ = sr.Close() }()
		o, err := s.sessionOwner(sr)
		if len(parts) == 2 {
			return o, 0o700, err
		}
		return o, 0o755, err
	}
}
