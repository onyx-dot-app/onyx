// Package files serves the file calls and the session saves of the guest
// daemon. With a session ID, every path is relative to the session directory
// <SessionsRoot>/<session_id>, which is opened as an os.Root: a path that
// leaves it (with ".." or a symlink) fails. With no session ID, the read,
// write, list, delete and zip calls take an absolute path anywhere in the VM
// except DeniedVMPaths. A path in OnyxRoot is confined like a session path:
// the daemon opens OnyxRoot as an os.Root, so no link redirects a call out
// of it.
package files

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"unicode/utf8"

	"github.com/klauspost/compress/zstd"
)

// Errors of this package. Calls wrap them; test with errors.Is.
var (
	ErrInvalid  = errors.New("invalid argument")
	ErrNotFound = errors.New("not found")
	ErrExists   = errors.New("already exists")
	ErrLimit    = errors.New("limit exceeded")
	ErrArchive  = errors.New("invalid archive")
	ErrInUse    = errors.New("in use")
)

const (
	// DefaultSessionsRoot holds one directory per session.
	DefaultSessionsRoot = "/home/onyx/workspaces"
	// DefaultOnyxRoot holds the files that Onyx writes outside every session.
	DefaultOnyxRoot = "/tmp/onyx"
	// GiB is 1 << 30 bytes.
	GiB = int64(1) << 30
	// ChunkBytes is the size of a data message the daemon sends.
	ChunkBytes = 64 << 10
	// maxPathBytes and maxNameBytes are the Linux limits.
	maxPathBytes  = 4096
	maxNameBytes  = 255
	stagingPrefix = ".craft-restore-"
	oldPrefix     = ".craft-old-"
	writePrefix   = ".craft-write-"
	adoptPrefix   = ".craft-adopt-"
)

// TopFilesRoot is the archive directory that holds the session's top-level
// regular files. Restore moves its files back to the top level. A daemon
// without this rule restores it as a normal directory, so its restore does
// not fail. A capture with a TopFilesRoot root takes the files of that
// session directory back into the archive.
const TopFilesRoot = ".onyx-top-level"

// DefaultCaptureRoots are the session directories that a save holds.
var DefaultCaptureRoots = []string{"attachments"}

// DefaultCaptureExclude are names that a save leaves out at any depth:
// dependencies, build output and caches. A directory with pyvenv.cfg is
// always left out too.
var DefaultCaptureExclude = []string{
	"node_modules", ".venv", "venv", "__pycache__", ".next", ".cache", ".npm", ".pnpm-store", ".yarn", ".bun",
	".pytest_cache", ".mypy_cache", ".ruff_cache", ".turbo", ".parcel-cache",
}

// Limits bound one capture or restore. 0 means the default.
type Limits struct {
	// StoredBytes caps the archive (zstd) bytes.
	StoredBytes int64
	// ExpandedBytes caps the total bytes of the files.
	ExpandedBytes int64
	// Entries caps files plus directories.
	Entries int64
}

// DefaultLimits are 1 GiB stored, 4 GiB expanded and 500,000 entries.
var DefaultLimits = Limits{StoredBytes: GiB, ExpandedBytes: 4 * GiB, Entries: 500_000}

// Config configures a Store. Zero values take the defaults.
type Config struct {
	SessionsRoot string
	// OnyxRoot: calls with no session ID open paths in it through an
	// os.Root and follow no link out of it.
	OnyxRoot string
	// SkillsRoot: InstallSkill puts each skill in a folder here, as root.
	// The daemon refuses one that is a link or that another user owns; the
	// image makes its parents root's.
	SkillsRoot string
	// ReadLinkRoots: a top-level link of a session (for example
	// user_library) that points into one of these directories can be
	// followed by Read, List and Zip.
	ReadLinkRoots []string
	// DeniedVMPaths: nil means DefaultDeniedVMPaths.
	DeniedVMPaths []string
	// MaxFileBytes caps one Read, Write or Upload. Default 1 GiB.
	MaxFileBytes int64
	// MaxZipBytes caps the input of one Zip. Default 1 GiB.
	MaxZipBytes int64
	// MaxZipEntries caps the files plus directories of one Zip. Default
	// 100,000.
	MaxZipEntries int
	CaptureRoots  []string
	// CaptureExclude: nil means DefaultCaptureExclude.
	CaptureExclude []string
	// Limits are the daemon's own capture and restore limits. A request may
	// only lower them.
	Limits Limits
	// ZstdLevel of a capture. 0 means zstd.SpeedFastest (about zstd -1): on
	// 2 vCPUs it is ~9x faster than SpeedDefault and only a few percent larger.
	ZstdLevel zstd.EncoderLevel
	// Owner gets the files and directories that Write, Upload and Restore
	// make, the session directories and OnyxRoot. Nil: they keep the
	// daemon's user.
	Owner *Owner
}

// Owner is a numeric user and group.
type Owner struct {
	UID, GID int
}

// DefaultOwner is the sandbox user of the Craft runtime image.
const DefaultOwner = "1000:1000"

// ParseOwner reads "uid:gid". Empty means no owner change (nil).
func ParseOwner(s string) (*Owner, error) {
	if s == "" {
		return nil, nil
	}
	u, g, ok := strings.Cut(s, ":")
	uid, uerr := strconv.ParseUint(u, 10, 31)
	gid, gerr := strconv.ParseUint(g, 10, 31)
	if !ok || uerr != nil || gerr != nil {
		return nil, fmt.Errorf("owner %q is not uid:gid", s)
	}
	return &Owner{UID: int(uid), GID: int(gid)}, nil
}

// Store runs the file calls.
type Store struct {
	cfg Config
	// chown changes the owner of an open file; name is its path in its
	// root, for errors. Tests replace it.
	chown func(f *os.File, name string, uid, gid int) error

	mu    sync.Mutex
	locks map[string]chan struct{}
}

// New checks cfg and returns a Store.
func New(cfg Config) (*Store, error) {
	if cfg.SessionsRoot == "" {
		cfg.SessionsRoot = DefaultSessionsRoot
	}
	cfg.SessionsRoot = path.Clean(cfg.SessionsRoot)
	if !filepath.IsAbs(cfg.SessionsRoot) || cfg.SessionsRoot == "/" {
		return nil, fmt.Errorf("sessions root %q is not an absolute directory below /", cfg.SessionsRoot)
	}
	if cfg.OnyxRoot == "" {
		cfg.OnyxRoot = DefaultOnyxRoot
	}
	cfg.OnyxRoot = path.Clean(cfg.OnyxRoot)
	if !filepath.IsAbs(cfg.OnyxRoot) || cfg.OnyxRoot == "/" {
		return nil, fmt.Errorf("onyx root %q is not an absolute directory below /", cfg.OnyxRoot)
	}
	if cfg.SkillsRoot == "" {
		cfg.SkillsRoot = DefaultSkillsRoot
	}
	cfg.SkillsRoot = path.Clean(cfg.SkillsRoot)
	if !filepath.IsAbs(cfg.SkillsRoot) || cfg.SkillsRoot == "/" {
		return nil, fmt.Errorf("skills root %q is not an absolute directory below /", cfg.SkillsRoot)
	}
	for _, r := range cfg.ReadLinkRoots {
		if !filepath.IsAbs(r) {
			return nil, fmt.Errorf("read link root %q is not absolute", r)
		}
	}
	if cfg.DeniedVMPaths == nil {
		cfg.DeniedVMPaths = DefaultDeniedVMPaths
	}
	for _, d := range cfg.DeniedVMPaths {
		if !filepath.IsAbs(d) {
			return nil, fmt.Errorf("denied VM path %q is not absolute", d)
		}
	}
	if cfg.MaxFileBytes == 0 {
		cfg.MaxFileBytes = GiB
	}
	if cfg.MaxZipBytes == 0 {
		cfg.MaxZipBytes = GiB
	}
	if cfg.MaxZipEntries == 0 {
		cfg.MaxZipEntries = 100_000
	}
	if cfg.CaptureRoots == nil {
		cfg.CaptureRoots = DefaultCaptureRoots
	}
	if cfg.CaptureExclude == nil {
		cfg.CaptureExclude = DefaultCaptureExclude
	}
	if err := checkNames(cfg.CaptureRoots); err != nil {
		return nil, fmt.Errorf("capture roots: %w", err)
	}
	if len(cfg.CaptureRoots) == 0 {
		return nil, errors.New("no capture roots")
	}
	if cfg.ZstdLevel == 0 {
		cfg.ZstdLevel = zstd.SpeedFastest
	}
	if cfg.Limits.StoredBytes == 0 {
		cfg.Limits.StoredBytes = DefaultLimits.StoredBytes
	}
	if cfg.Limits.ExpandedBytes == 0 {
		cfg.Limits.ExpandedBytes = DefaultLimits.ExpandedBytes
	}
	if cfg.Limits.Entries == 0 {
		cfg.Limits.Entries = DefaultLimits.Entries
	}
	if cfg.MaxFileBytes < 0 || cfg.MaxZipBytes < 0 || cfg.MaxZipEntries < 0 ||
		cfg.Limits.StoredBytes < 0 || cfg.Limits.ExpandedBytes < 0 || cfg.Limits.Entries < 0 {
		return nil, errors.New("limits must not be negative")
	}
	if o := cfg.Owner; o != nil && (o.UID < 0 || o.GID < 0) {
		return nil, errors.New("owner uid and gid must not be negative")
	}
	st := &Store{cfg: cfg, chown: chownFile, locks: map[string]chan struct{}{}}
	if err := st.checkVMPath(cfg.OnyxRoot); err != nil {
		return nil, fmt.Errorf("onyx root: %w", err)
	}
	return st, nil
}

func chownFile(f *os.File, _ string, uid, gid int) error { return f.Chown(uid, gid) }

// own gives name in root to the configured owner. It changes the entry
// through an open handle, never a link's target.
func (s *Store) own(root *os.Root, name string) error {
	if s.cfg.Owner == nil {
		return nil
	}
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fmt.Errorf("set the owner of %s: %w", name, err)
	}
	defer func() { _ = f.Close() }()
	return s.ownFile(f, name)
}

func (s *Store) ownFile(f *os.File, name string) error {
	if s.cfg.Owner == nil {
		return nil
	}
	if err := s.chown(f, name, s.cfg.Owner.UID, s.cfg.Owner.GID); err != nil {
		return fmt.Errorf("set the owner of %s: %w", name, err)
	}
	return nil
}

// mkdirAll makes dir and its missing parents in root (mode 0755), each owned
// by the configured owner. Directories that exist keep their owner.
func (s *Store) mkdirAll(root *os.Root, dir string) error {
	if dir == "." {
		return nil
	}
	parts := strings.Split(dir, "/")
	for i := range parts {
		p := strings.Join(parts[:i+1], "/")
		err := root.Mkdir(p, 0o755)
		if err == nil {
			if err := s.own(root, p); err != nil {
				// A retry must not find it as an existing directory.
				_ = root.Remove(p)
				return err
			}
			continue
		}
		if !errors.Is(err, fs.ErrExist) {
			return fsErr(err)
		}
		fi, err := root.Stat(p)
		if err != nil {
			return fsErr(err)
		}
		if !fi.IsDir() {
			return fmt.Errorf("%w: %s is not a directory", ErrInvalid, p)
		}
	}
	return nil
}

// Config returns the effective configuration.
func (s *Store) Config() Config { return s.cfg }

// limits merges request limits with the daemon's own.
func (s *Store) limits(req Limits) (Limits, error) {
	out := s.cfg.Limits
	pick := func(name string, v, max int64, dst *int64) error {
		switch {
		case v < 0:
			return fmt.Errorf("%w: %s must not be negative", ErrInvalid, name)
		case v > max:
			return fmt.Errorf("%w: %s %d is over the daemon limit %d", ErrInvalid, name, v, max)
		case v > 0:
			*dst = v
		}
		return nil
	}
	if err := pick("max_stored_bytes", req.StoredBytes, s.cfg.Limits.StoredBytes, &out.StoredBytes); err != nil {
		return out, err
	}
	if err := pick("max_expanded_bytes", req.ExpandedBytes, s.cfg.Limits.ExpandedBytes, &out.ExpandedBytes); err != nil {
		return out, err
	}
	if err := pick("max_entries", req.Entries, s.cfg.Limits.Entries, &out.Entries); err != nil {
		return out, err
	}
	return out, nil
}

// DefaultDeniedVMPaths are the VM paths that a call with no session ID
// refuses: kernel interfaces and the daemon's own state (its key and Init
// state). This guards the file API callers against mistakes; the commands
// run as the sandbox user, not root.
var DefaultDeniedVMPaths = []string{"/proc", "/sys", "/dev", "/run/craft-fc"}

// SessionDir returns the absolute directory of a session and makes it if it
// is missing.
func (s *Store) SessionDir(id string) (string, error) {
	r, err := s.openSession(id, true)
	if err != nil {
		return "", err
	}
	_ = r.Close()
	return filepath.Join(s.cfg.SessionsRoot, id), nil
}

// SessionPath checks a session ID and returns the session directory. It
// makes nothing.
func (s *Store) SessionPath(id string) (string, error) {
	if err := ValidSessionID(id); err != nil {
		return "", err
	}
	return filepath.Join(s.cfg.SessionsRoot, id), nil
}

// CheckSession tells whether OwnSession can take session id: it is missing
// or a directory. It changes no session.
func (s *Store) CheckSession(id string) error {
	if err := ValidSessionID(id); err != nil {
		return err
	}
	sessions, err := s.openOwnedDir(path.Dir(s.cfg.SessionsRoot), path.Base(s.cfg.SessionsRoot), true)
	if err != nil {
		return err
	}
	defer func() { _ = sessions.Close() }()
	fi, err := sessions.Lstat(id)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		return fsErr(err)
	}
	if !fi.IsDir() {
		return fmt.Errorf("%w: session %s is not a directory", ErrInvalid, id)
	}
	return nil
}

// OwnSession gives the session directory and all in it to uid:gid and
// closes it to other users. It removes links and other special files, so
// that the browser never writes through one. It never follows a link. A
// session directory that other users could open is first replaced by a
// private copy (see privateSession).
func (s *Store) OwnSession(id string, uid, gid int) error {
	unlock, err := s.lock(context.Background(), id)
	if err != nil {
		return err
	}
	defer unlock()
	root, err := s.privateSession(id, Owner{UID: uid, GID: gid})
	if err != nil {
		return err
	}
	defer func() { _ = root.Close() }()
	return fsErr(fs.WalkDir(root.FS(), ".", func(p string, d fs.DirEntry, err error) error {
		if err == nil {
			err = ownEntry(root, p, d, uid, gid)
		}
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		return err
	}))
}

func ownEntry(root *os.Root, p string, d fs.DirEntry, uid, gid int) error {
	if !d.IsDir() && !d.Type().IsRegular() {
		return root.Remove(p)
	}
	fi, err := d.Info()
	if err != nil {
		return err
	}
	// A second link can name a file outside the profile, which the
	// browser user must not get.
	if st, ok := fi.Sys().(*syscall.Stat_t); ok && !d.IsDir() && st.Nlink > 1 {
		return root.Remove(p)
	}
	mode := fi.Mode().Perm() & 0o700
	if d.IsDir() {
		mode = 0o700
	}
	if err := root.Lchown(p, uid, gid); err != nil {
		return err
	}
	return root.Chmod(p, mode)
}

// privateSession opens the session directory so that only o can open it: o
// owns it and its mode is 0700. The daemon makes a missing one with mode
// 0700 before o gets it, so no other user opens it on the way. A process
// can keep a handle to a file of a session directory that was open to other
// users, and an owner change does not close that handle. So such a
// directory is replaced by a private copy of its directories and regular
// files, and the old files are deleted (see adoptSession). Callers hold the
// session lock.
func (s *Store) privateSession(id string, o Owner) (*os.Root, error) {
	if err := ValidSessionID(id); err != nil {
		return nil, err
	}
	sessions, err := s.openOwnedDir(path.Dir(s.cfg.SessionsRoot), path.Base(s.cfg.SessionsRoot), true)
	if err != nil {
		return nil, err
	}
	defer func() { _ = sessions.Close() }()
	removeAdoptLeftovers(sessions, id)
	return s.makePrivate(sessions, id, o)
}

// makePrivate is privateSession in the open sessions root, without the
// removal of adoption leftovers.
func (s *Store) makePrivate(sessions *os.Root, id string, o Owner) (*os.Root, error) {
	if err := sessions.Mkdir(id, 0o700); err == nil {
		if err := s.ownPrivate(sessions, id, o); err != nil {
			_ = sessions.Remove(id)
			return nil, err
		}
	} else if !errors.Is(err, fs.ErrExist) {
		return nil, fsErr(err)
	}
	r, err := s.openChildDir(sessions, id, false)
	if err != nil {
		return nil, err
	}
	fi, err := r.Stat(".")
	if err != nil {
		_ = r.Close()
		return nil, fsErr(err)
	}
	if st, ok := fi.Sys().(*syscall.Stat_t); ok && int(st.Uid) == o.UID && fi.Mode().Perm()&0o077 == 0 {
		return r, nil
	}
	_ = r.Close()
	if err := s.adoptSession(sessions, id, o); err != nil {
		return nil, fmt.Errorf("make session %s private: %w", id, err)
	}
	return s.openChildDir(sessions, id, false)
}

// ownPrivate gives name in root to o, with mode 0700 for a directory and
// the owner bits only for a file, through an open handle.
func (s *Store) ownPrivate(root *os.Root, name string, o Owner) error {
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return fsErr(err)
	}
	defer func() { _ = f.Close() }()
	fi, err := f.Stat()
	if err != nil {
		return err
	}
	mode := fi.Mode().Perm() & 0o700
	if fi.IsDir() {
		mode = 0o700
	}
	if err := s.chown(f, name, o.UID, o.GID); err != nil {
		return fmt.Errorf("set the owner of %s: %w", name, err)
	}
	return f.Chmod(mode)
}

// adoptStep runs at the steps of an adoption when it is set. Tests stop
// the process there.
var adoptStep func(step string)

func adoptAt(step string) {
	if adoptStep != nil {
		adoptStep(step)
	}
}

// adoptTries is how many copies adoptSession makes before it fails when
// the old tree changes during each copy.
const adoptTries = 3

var errAdoptChanged = errors.New("the session changed during each copy")

// adoptName is the prefix of the copy, and after the swap of the old tree,
// of session id in the sessions root.
func adoptName(id string) string { return adoptPrefix + id + "-" }

// isAdoptLeftover tells if name is a copy or old tree of an adoption of
// session id: adoptName(id) and then only the random hex part. A session ID
// can hold "-", so ".craft-adopt-a-b-<hex>" of session "a-b" is not one of
// session "a".
func isAdoptLeftover(name, id string) bool {
	rest, ok := strings.CutPrefix(name, adoptName(id))
	if !ok || len(rest) != randHexLen {
		return false
	}
	_, err := hex.DecodeString(rest)
	return err == nil
}

// removeAdoptLeftovers removes what an adoption of session id left when the
// daemon stopped: a copy that was not swapped in, or the old tree after the
// swap. The session name holds the old tree or the private copy, never
// nothing. Callers hold the session lock of id, so it touches only the
// leftovers of id: an adoption of another session can be in progress.
func removeAdoptLeftovers(sessions *os.Root, id string) {
	ents, err := fs.ReadDir(sessions.FS(), ".")
	if err != nil {
		return
	}
	for _, e := range ents {
		if isAdoptLeftover(e.Name(), id) {
			_ = sessions.RemoveAll(e.Name())
		}
	}
}

// adoptSession puts a private copy of session id, given to o, in the place
// of the session directory, and deletes the old files: a handle that
// another process kept names no file of the copy. A write through a kept
// handle after the copy would be lost with the old files, so a session that
// a process can still write is not adopted (ErrInUse), before the old tree
// changes and again just before the swap. Before the copy the old tree is
// closed to its users, so no file appears, goes or moves in it, and no
// process opens a file of it again. The copy is made again when a copied
// file changed. The copy and the old tree change names in one step, so a
// daemon that stops at any time leaves one of them in place.
func (s *Store) adoptSession(sessions *os.Root, id string, o Owner) error {
	src, err := s.openChildDir(sessions, id, false)
	if err != nil {
		return err
	}
	defer func() { _ = src.Close() }()
	if err := noWriter(src); err != nil {
		return err
	}
	if err := closeTree(src); err != nil {
		return fmt.Errorf("close the old session to its users: %w", fsErr(err))
	}
	for try := 1; ; try++ {
		tmp := randName(adoptName(id))
		copied, err := s.copySession(sessions, src, tmp, o)
		adoptAt("copied")
		if err == nil {
			err = sameFiles(src, copied)
		}
		if err == nil {
			err = noWriter(src)
		}
		if err == nil {
			if err = exchange(sessions, tmp, id); err == nil {
				adoptAt("exchanged")
				_ = sessions.RemoveAll(tmp)
				return nil
			}
		}
		_ = sessions.RemoveAll(tmp)
		if !errors.Is(err, errAdoptChanged) || try == adoptTries {
			return fsErr(err)
		}
	}
}

// noWriter returns ErrInUse when a process can write a file of src through
// a handle that it holds.
func noWriter(src *os.Root) error {
	p, err := openWriter(src)
	if err != nil {
		return fmt.Errorf("find the processes that write the old session: %w", err)
	}
	if p != "" {
		return fmt.Errorf("%w: a process can write %s of the old session through an open file; stop it and try again", ErrInUse, p)
	}
	return nil
}

// closeTree gives every directory in r to the daemon user with mode 0700,
// parents before their children. After it, another user cannot open, make,
// remove or rename a file in r, also through a directory handle that it
// kept. Files keep their owner and mode.
func closeTree(r *os.Root) error {
	uid, gid := os.Geteuid(), os.Getegid()
	return fs.WalkDir(r.FS(), ".", func(p string, d fs.DirEntry, err error) error {
		// Only directories: once each one is the daemon's with mode 0700, the
		// old owner reaches no file by path. A file can have a second link
		// outside the tree, so its owner and mode stay as they are.
		if err == nil && d.IsDir() {
			// The parent is closed already, so p cannot become a link.
			err = errors.Join(r.Lchown(p, uid, gid), r.Chmod(p, 0o700))
		}
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		return err
	})
}

// copiedFile is the state of a source file when it was copied, and the
// SHA-256 of the bytes that the copy read.
type copiedFile struct {
	path  string
	ino   uint64
	ctime syscall.Timespec
	size  int64
	sum   [sha256.Size]byte
}

// copySession copies the directories and the regular files with one link
// of src into the new directory tmp of sessions, which only the daemon user
// can open until it is given to o.
func (s *Store) copySession(sessions, src *os.Root, tmp string, o Owner) ([]copiedFile, error) {
	if err := sessions.Mkdir(tmp, 0o700); err != nil {
		return nil, fsErr(err)
	}
	dst, err := sessions.OpenRoot(tmp)
	if err != nil {
		return nil, fsErr(err)
	}
	defer func() { _ = dst.Close() }()
	var copied []copiedFile
	err = fs.WalkDir(src.FS(), ".", func(p string, d fs.DirEntry, err error) error {
		switch {
		case errors.Is(err, fs.ErrNotExist):
			return nil
		case err != nil:
			return err
		case p == ".":
			return nil
		case d.IsDir():
			if err := dst.Mkdir(p, 0o700); err != nil {
				return err
			}
		case d.Type().IsRegular():
			fi, sum, err := copyPrivate(src, dst, p)
			if err != nil || fi == nil {
				return err
			}
			st := fi.Sys().(*syscall.Stat_t)
			copied = append(copied, copiedFile{path: p, ino: st.Ino, ctime: changeTime(st), size: fi.Size(), sum: sum})
		default:
			return nil
		}
		return s.ownPrivate(dst, p, o)
	})
	if err != nil {
		return nil, fsErr(err)
	}
	return copied, s.ownPrivate(sessions, tmp, o)
}

// sameFiles returns errAdoptChanged when a copied file of src changed after
// the copy read it. It compares the bytes too: a write of the same size
// within one tick of a coarse change-time clock keeps the inode, size and
// change time.
func sameFiles(src *os.Root, copied []copiedFile) error {
	for _, c := range copied {
		fi, err := src.Lstat(c.path)
		if err != nil {
			return fmt.Errorf("%w: %v", errAdoptChanged, err)
		}
		st := fi.Sys().(*syscall.Stat_t)
		if st.Ino != c.ino || changeTime(st) != c.ctime || fi.Size() != c.size {
			return fmt.Errorf("%w: %s", errAdoptChanged, c.path)
		}
		sum, err := fileSum(src, c.path)
		if err != nil {
			return fmt.Errorf("%w: %v", errAdoptChanged, err)
		}
		if sum != c.sum {
			return fmt.Errorf("%w: %s", errAdoptChanged, c.path)
		}
	}
	return nil
}

// fileSum returns the SHA-256 of the regular file p of src.
func fileSum(src *os.Root, p string) ([sha256.Size]byte, error) {
	var sum [sha256.Size]byte
	f, err := src.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return sum, err
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return sum, err
	}
	copy(sum[:], h.Sum(nil))
	return sum, nil
}

// copyPrivate copies the regular file p of src to a new file in dst with
// the owner bits of p. It returns the state of p before the read and the
// SHA-256 of the copied bytes, or a nil state for a file that is not
// regular when it is open or that has a second link, which can name a file
// outside the session.
func copyPrivate(src, dst *os.Root, p string) (fs.FileInfo, [sha256.Size]byte, error) {
	var sum [sha256.Size]byte
	in, err := src.OpenFile(p, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ELOOP) {
		return nil, sum, nil
	}
	if err != nil {
		return nil, sum, err
	}
	defer func() { _ = in.Close() }()
	fi, err := in.Stat()
	if err != nil {
		return nil, sum, err
	}
	if st, ok := fi.Sys().(*syscall.Stat_t); !fi.Mode().IsRegular() || (ok && st.Nlink > 1) {
		return nil, sum, nil
	}
	out, err := dst.OpenFile(p, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return nil, sum, err
	}
	h := sha256.New()
	_, err = io.Copy(io.MultiWriter(out, h), in)
	if cerr := out.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = dst.Chmod(p, fi.Mode().Perm()&0o700)
	}
	if err != nil {
		return nil, sum, err
	}
	copy(sum[:], h.Sum(nil))
	return fi, sum, nil
}

// CopyOut copies regular files of session id into dst, the n-th one as
// "<n>/<its base name>", and gives the copies to o (nil: no owner change).
// It opens each file through the session's os.Root, so a path or a link
// never leaves the session directory, and as reader (nil: the daemon user),
// so it copies only a file that reader can open. The files hold at most
// maxBytes in all; it checks that before it copies. A file that grows
// meanwhile is cut at its checked size, and a file that becomes shorter
// fails the copy. It returns the copies' paths in
// dst.
func (s *Store) CopyOut(id string, paths []string, maxBytes int64, dst *os.Root, o *Owner, reader *syscall.Credential) ([]string, error) {
	if len(paths) == 0 {
		return nil, fmt.Errorf("%w: no paths", ErrInvalid)
	}
	sr, err := s.openSession(id, false)
	if err != nil {
		return nil, err
	}
	defer func() { _ = sr.Close() }()
	type source struct {
		f    *os.File
		name string
		size int64
	}
	srcs := make([]source, 0, len(paths))
	defer func() {
		for _, src := range srcs {
			_ = src.f.Close()
		}
	}()
	var total int64
	for _, p := range paths {
		rel, err := cleanPath(p)
		if err != nil {
			return nil, err
		}
		if rel == "." {
			return nil, fmt.Errorf("%w: %q is not a file", ErrInvalid, p)
		}
		f, err := openAs(reader, func() (*os.File, error) { return sr.OpenFile(rel, os.O_RDONLY|syscall.O_NONBLOCK, 0) })
		if errors.Is(err, fs.ErrPermission) {
			return nil, fmt.Errorf("%w: the command user cannot read %s", ErrInvalid, rel)
		}
		if err != nil {
			return nil, fsErr(err)
		}
		fi, err := f.Stat()
		if err == nil && !fi.Mode().IsRegular() {
			err = fmt.Errorf("%w: %s is not a regular file", ErrInvalid, rel)
		}
		if err != nil {
			_ = f.Close()
			return nil, err
		}
		srcs = append(srcs, source{f: f, name: path.Base(rel), size: fi.Size()})
		if total += fi.Size(); total > maxBytes {
			return nil, fmt.Errorf("%w: the files are over %d MiB", ErrLimit, maxBytes>>20)
		}
	}
	if copyOutChecked != nil {
		copyOutChecked()
	}
	out := make([]string, 0, len(srcs))
	for i, src := range srcs {
		dir := strconv.Itoa(i)
		if err := dst.Mkdir(dir, 0o700); err != nil {
			return nil, fsErr(err)
		}
		name := dir + "/" + src.name
		w, err := dst.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
		if err != nil {
			return nil, fsErr(err)
		}
		// CopyN fails on a file that is shorter than its checked size now,
		// so a copy never takes part of a file.
		_, err = io.CopyN(w, src.f, src.size)
		if cerr := w.Close(); err == nil {
			err = cerr
		}
		if err != nil {
			return nil, err
		}
		if o != nil {
			if err := errors.Join(s.ownPrivate(dst, dir, *o), s.ownPrivate(dst, name, *o)); err != nil {
				return nil, err
			}
		}
		out = append(out, name)
	}
	return out, nil
}

// copyOutChecked runs in CopyOut after the size check when it is set.
// Tests change the files there.
var copyOutChecked func()

// openAs runs open with the file system identity c. The daemon's own
// identity (nil c, or c is the daemon user) needs no thread of its own.
func openAs(c *syscall.Credential, open func() (*os.File, error)) (*os.File, error) {
	if c == nil || (int(c.Uid) == os.Geteuid() && int(c.Gid) == os.Getegid()) {
		return open()
	}
	return openAsThread(c, open)
}

// BrowserDownloads makes the session directory and its downloads folder.
// With a browser identity c, its group may write in the folder, so the
// browser can save the chat's downloads there, and the call fails when c
// cannot open the folder (a chat directory that is closed to it). The chat
// directory keeps its mode.
func (s *Store) BrowserDownloads(id string, c *syscall.Credential) error {
	sr, err := s.openSession(id, true)
	if err != nil {
		return err
	}
	defer func() { _ = sr.Close() }()
	dl, err := s.openChildDir(sr, "downloads", true)
	if err != nil {
		return err
	}
	defer func() { _ = dl.Close() }()
	if c == nil {
		return nil
	}
	if err := fsErr(errors.Join(dl.Chown(".", -1, int(c.Gid)), dl.Chmod(".", 0o775))); err != nil {
		return err
	}
	f, err := openAs(c, func() (*os.File, error) {
		return os.OpenFile(filepath.Join(s.cfg.SessionsRoot, id, "downloads"), os.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW, 0)
	})
	if errors.Is(err, fs.ErrPermission) {
		return fmt.Errorf("%w: the browser cannot open the downloads folder of %s: its directory is closed to other users", ErrInvalid, id)
	}
	if err != nil {
		return fsErr(err)
	}
	return f.Close()
}

func vmPath(p string) (string, error) {
	if strings.ContainsRune(p, 0) || !utf8.ValidString(p) || len(p) > maxPathBytes {
		return "", fmt.Errorf("%w: bad path %q", ErrInvalid, p)
	}
	if !strings.HasPrefix(p, "/") {
		return "", fmt.Errorf("%w: with no session_id the path must be absolute, got %q", ErrInvalid, p)
	}
	return path.Clean(p), nil
}

func (s *Store) checkVMPath(p string) error {
	for _, d := range s.cfg.DeniedVMPaths {
		if p == d || strings.HasPrefix(p, strings.TrimSuffix(d, "/")+"/") {
			return fmt.Errorf("%w: %s is not reachable through the file calls", ErrInvalid, p)
		}
	}
	return nil
}

func (s *Store) resolveVM(abs string) (string, error) {
	if err := s.checkVMPath(abs); err != nil {
		return "", err
	}
	real, err := filepath.EvalSymlinks(abs)
	if err != nil {
		return "", fsErr(err)
	}
	if err := s.checkVMPath(real); err != nil {
		return "", err
	}
	return real, nil
}

func (s *Store) openVMRead(p string) (readTarget, error) {
	abs, err := vmPath(p)
	if err != nil {
		return readTarget{}, err
	}
	if rel, ok := s.onyxRel(abs); ok {
		r, err := s.openOnyx(false)
		if err != nil {
			return readTarget{}, err
		}
		return readTarget{root: r, rel: rel, display: s.cfg.OnyxRoot}, nil
	}
	real, err := s.resolveVM(abs)
	if err != nil {
		return readTarget{}, err
	}
	fi, err := os.Stat(real)
	if err != nil {
		return readTarget{}, fsErr(err)
	}
	if fi.IsDir() {
		r, err := os.OpenRoot(real)
		if err != nil {
			return readTarget{}, fsErr(err)
		}
		return readTarget{root: r, rel: ".", absTop: abs, vmReal: real, deny: s.checkVMPath}, nil
	}
	r, err := os.OpenRoot(filepath.Dir(real))
	if err != nil {
		return readTarget{}, fsErr(err)
	}
	return readTarget{root: r, rel: filepath.Base(real), absTop: abs, absFile: true}, nil
}

// vmEntry is a write or delete target of a call with no session: a root on
// the resolved parent, the name in it, the requested path and the resolved
// path.
type vmEntry struct {
	root            *os.Root
	name, abs, real string
}

// openVMEntry opens the parent of an absolute path for a write or delete.
// mkParents makes missing parents first. followLink resolves a symlink in
// the last part to its existing target (a write); a delete removes the link.
// A path in OnyxRoot opens as an os.Root on OnyxRoot and its path in it,
// with no link followed out of it: the call makes the missing parents.
func (s *Store) openVMEntry(p string, mkParents, followLink bool) (vmEntry, error) {
	abs, err := vmPath(p)
	if err != nil {
		return vmEntry{}, err
	}
	if abs == "/" {
		return vmEntry{}, fmt.Errorf("%w: path is the VM root", ErrInvalid)
	}
	if rel, ok := s.onyxRel(abs); ok {
		if rel == "." {
			return vmEntry{}, fmt.Errorf("%w: path is the onyx root", ErrInvalid)
		}
		r, err := s.openOnyx(mkParents)
		return vmEntry{root: r, name: rel, abs: abs}, err
	}
	if err := s.checkVMPath(abs); err != nil {
		return vmEntry{}, err
	}
	target := abs
	if fi, err := os.Lstat(abs); followLink && err == nil && fi.Mode()&fs.ModeSymlink != 0 {
		if real, err := filepath.EvalSymlinks(abs); err == nil {
			target = real
		}
	}
	parent, name := path.Dir(target), path.Base(target)
	if mkParents {
		if err := s.mkdirVM(parent); err != nil {
			return vmEntry{}, err
		}
	}
	real, err := s.resolveVM(parent)
	if err != nil {
		return vmEntry{}, err
	}
	full := path.Join(real, name)
	if err := s.checkVMPath(full); err != nil {
		return vmEntry{}, err
	}
	r, err := os.OpenRoot(real)
	if err != nil {
		return vmEntry{}, fsErr(err)
	}
	return vmEntry{root: r, name: name, abs: abs, real: full}, nil
}

// checkVMTree refuses a directory that holds a denied path (a recursive
// delete of it would remove that path).
func (s *Store) checkVMTree(dir string) error {
	for _, d := range s.cfg.DeniedVMPaths {
		if d == dir || dir == "/" || strings.HasPrefix(d, strings.TrimSuffix(dir, "/")+"/") {
			return fmt.Errorf("%w: %s holds %s, which is not reachable through the file calls", ErrInvalid, dir, d)
		}
	}
	return nil
}

// mkdirVM makes dir and its missing parents. It checks the deepest existing
// parent first, so a link into a denied path gets no new directories.
func (s *Store) mkdirVM(dir string) error {
	existing := dir
	for existing != "/" {
		if _, err := os.Lstat(existing); err == nil {
			break
		}
		existing = path.Dir(existing)
	}
	real, err := s.resolveVM(existing)
	if err != nil {
		return err
	}
	if err := s.checkVMPath(path.Join(real, strings.TrimPrefix(dir, existing))); err != nil {
		return err
	}
	return fsErr(os.MkdirAll(dir, 0o755))
}

func (s *Store) onyxRel(abs string) (string, bool) {
	if abs == s.cfg.OnyxRoot {
		return ".", true
	}
	rel, ok := strings.CutPrefix(abs, s.cfg.OnyxRoot+"/")
	return rel, ok
}

func (s *Store) openOnyx(create bool) (*os.Root, error) {
	return s.openOwnedDir(path.Dir(s.cfg.OnyxRoot), path.Base(s.cfg.OnyxRoot), create)
}

// openOwnedDir opens the directory name in parent as an os.Root; see
// openChildDir.
func (s *Store) openOwnedDir(parent, name string, create bool) (*os.Root, error) {
	base, err := os.OpenRoot(parent)
	if err != nil {
		return nil, fsErr(err)
	}
	defer func() { _ = base.Close() }()
	return s.openChildDir(base, name, create)
}

// openChildDir opens the directory name in base as an os.Root. With create,
// a missing one is made (mode 0755) and given to the owner. It must be a
// directory, not a link, also when a command swaps it meanwhile.
func (s *Store) openChildDir(base *os.Root, name string, create bool) (*os.Root, error) {
	fi, err := base.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) && create {
		mkErr := base.Mkdir(name, 0o755)
		if mkErr == nil {
			if mkErr = s.own(base, name); mkErr != nil {
				_ = base.Remove(name)
			}
		} else if errors.Is(mkErr, fs.ErrExist) {
			mkErr = nil
		}
		if mkErr != nil {
			return nil, mkErr
		}
		fi, err = base.Lstat(name)
	}
	if err != nil {
		return nil, fsErr(err)
	}
	if !fi.IsDir() {
		return nil, fmt.Errorf("%w: %s is not a directory", ErrInvalid, path.Join(base.Name(), name))
	}
	r, err := base.OpenRoot(name)
	if err != nil {
		return nil, fsErr(err)
	}
	opened, err := r.Stat(".")
	if err != nil || !os.SameFile(fi, opened) {
		_ = r.Close()
		return nil, fmt.Errorf("%w: %s changed while it was opened", ErrInvalid, path.Join(base.Name(), name))
	}
	return r, nil
}

// ValidSessionID applies the Init rules for a session ID.
func ValidSessionID(id string) error {
	if id == "" || len(id) > 128 || strings.ContainsAny(id, "/\\\x00") || id == "." || id == ".." ||
		strings.HasPrefix(id, ".") {
		return fmt.Errorf("%w: bad session id %q", ErrInvalid, id)
	}
	return nil
}

// checkNames requires single path components.
func checkNames(names []string) error {
	seen := map[string]bool{}
	for _, n := range names {
		if err := checkName(n); err != nil {
			return err
		}
		if seen[n] {
			return fmt.Errorf("%w: duplicate name %q", ErrInvalid, n)
		}
		seen[n] = true
	}
	return nil
}

func checkName(n string) error {
	if n == "" || n == "." || n == ".." || len(n) > maxNameBytes || strings.ContainsAny(n, "/\x00") || !utf8.ValidString(n) {
		return fmt.Errorf("%w: bad name %q", ErrInvalid, n)
	}
	return nil
}

// cleanPath makes a session-relative path: "/"-separated, no "." parts.
// A leading "/" is dropped (the pod runtime accepts it). ".." fails.
// The session directory itself is ".".
func cleanPath(p string) (string, error) {
	if strings.ContainsRune(p, 0) || !utf8.ValidString(p) || len(p) > maxPathBytes {
		return "", fmt.Errorf("%w: bad path %q", ErrInvalid, p)
	}
	var parts []string
	for _, c := range strings.Split(strings.TrimLeft(p, "/"), "/") {
		switch c {
		case "", ".":
			continue
		case "..":
			return "", fmt.Errorf("%w: path %q has \"..\"", ErrInvalid, p)
		}
		if len(c) > maxNameBytes {
			return "", fmt.Errorf("%w: a name in %q is too long", ErrInvalid, p)
		}
		parts = append(parts, c)
	}
	if len(parts) == 0 {
		return ".", nil
	}
	return strings.Join(parts, "/"), nil
}

// openSession opens the session directory. With create, a missing sessions
// root (in an existing parent) and session directory are made (mode 0755).
// Neither may be a symlink.
func (s *Store) openSession(id string, create bool) (*os.Root, error) {
	if err := ValidSessionID(id); err != nil {
		return nil, err
	}
	// The sandbox user owns the sessions root and its parent: it must not be
	// a link either.
	sessions, err := s.openOwnedDir(path.Dir(s.cfg.SessionsRoot), path.Base(s.cfg.SessionsRoot), create)
	if err != nil {
		return nil, err
	}
	defer func() { _ = sessions.Close() }()
	return s.openChildDir(sessions, id, create)
}

// readTarget is where a read call looks: a root and a path in it. display
// is the session-relative path of the root's top. absTop is the requested
// absolute path of a call with no session; absFile means rel is that file.
// vmReal is the resolved directory of the root; deny refuses denied paths
// below it in recursive calls.
type readTarget struct {
	root    *os.Root
	rel     string
	display string
	absTop  string
	absFile bool
	vmReal  string
	deny    func(string) error
}

func (t readTarget) denied(rel string) bool {
	return t.deny != nil && t.deny(path.Join(t.vmReal, rel)) != nil
}

// openRead opens the session for a read call. A path whose first part is a
// link into a ReadLinkRoots directory resolves in that directory. With no
// session ID, p is an absolute VM path.
func (s *Store) openRead(id, p string) (readTarget, error) {
	if id == "" {
		return s.openVMRead(p)
	}
	rel, err := cleanPath(p)
	if err != nil {
		return readTarget{}, err
	}
	sr, err := s.openSession(id, false)
	if err != nil {
		return readTarget{}, err
	}
	if rel != "." {
		first, rest, _ := strings.Cut(rel, "/")
		if ar := s.linkRoot(sr, first); ar != nil {
			_ = sr.Close()
			if rest == "" {
				rest = "."
			}
			return readTarget{root: ar, rel: rest, display: first}, nil
		}
	}
	return readTarget{root: sr, rel: rel}, nil
}

// linkRoot opens the target of a top-level session link if it is inside a
// ReadLinkRoots directory. Otherwise nil.
func (s *Store) linkRoot(sr *os.Root, name string) *os.Root {
	if len(s.cfg.ReadLinkRoots) == 0 {
		return nil
	}
	fi, err := sr.Lstat(name)
	if err != nil || fi.Mode()&fs.ModeSymlink == 0 {
		return nil
	}
	target, err := sr.Readlink(name)
	if err != nil || !filepath.IsAbs(target) {
		return nil
	}
	real, err := filepath.EvalSymlinks(target)
	if err != nil {
		return nil
	}
	for _, allowed := range s.cfg.ReadLinkRoots {
		ra, err := filepath.EvalSymlinks(allowed)
		if err != nil {
			continue
		}
		if real == ra || strings.HasPrefix(real, ra+string(filepath.Separator)) {
			r, err := os.OpenRoot(real)
			if err != nil {
				return nil
			}
			return r
		}
	}
	return nil
}

func (t readTarget) join(rel string) string {
	switch {
	case t.absTop != "" && (t.absFile || rel == "."):
		return t.absTop
	case t.absTop != "":
		return strings.TrimSuffix(t.absTop, "/") + "/" + rel
	case t.display == "":
		return rel
	case rel == ".":
		return t.display
	default:
		return t.display + "/" + rel
	}
}

func fsErr(err error) error {
	switch {
	case err == nil:
		return nil
	case errors.Is(err, fs.ErrNotExist):
		return fmt.Errorf("%w: %v", ErrNotFound, err)
	case errors.Is(err, fs.ErrExist):
		return fmt.Errorf("%w: %v", ErrExists, err)
	case errors.Is(err, syscall.ENOTDIR), errors.Is(err, syscall.ELOOP), strings.Contains(err.Error(), "path escapes from parent"):
		return fmt.Errorf("%w: %v", ErrInvalid, err)
	default:
		return err
	}
}

func (s *Store) lock(ctx context.Context, id string) (func(), error) {
	s.mu.Lock()
	ch := s.locks[id]
	if ch == nil {
		ch = make(chan struct{}, 1)
		s.locks[id] = ch
	}
	s.mu.Unlock()
	select {
	case ch <- struct{}{}:
		return func() { <-ch }, nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

// randHexLen is the length of the random part of a randName.
const randHexLen = 16

func randName(prefix string) string {
	var b [randHexLen / 2]byte
	_, _ = rand.Read(b[:])
	return prefix + hex.EncodeToString(b[:])
}

func parentOf(rel string) string {
	d := path.Dir(rel)
	if d == "" {
		return "."
	}
	return d
}
