package files

import (
	"archive/tar"
	"context"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"syscall"
	"testing"
)

type chownLog struct {
	mu    sync.Mutex
	names []string
	fail  bool
}

func (c *chownLog) use(s *Store) {
	s.chown = func(_ *os.File, name string, uid, gid int) error {
		c.mu.Lock()
		defer c.mu.Unlock()
		if uid != 1000 || gid != 1001 {
			return errors.New("wrong owner")
		}
		if c.fail {
			return syscall.EPERM
		}
		c.names = append(c.names, name)
		return nil
	}
}

// got returns the recorded names; temp names lose their random suffix.
func (c *chownLog) got() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	out := make([]string, 0, len(c.names))
	for _, n := range c.names {
		if i := strings.Index(n, writePrefix); i >= 0 {
			n = n[:i] + writePrefix + "*"
		}
		out = append(out, n)
	}
	return out
}

func ownedStore(t *testing.T) (*Store, string, *chownLog) {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	root := filepath.Join(dir, "workspace", "sessions")
	if err := os.Mkdir(filepath.Dir(root), 0o755); err != nil {
		t.Fatal(err)
	}
	s, err := New(Config{SessionsRoot: root, CaptureRoots: []string{"work", "attachments"}, Owner: &Owner{UID: 1000, GID: 1001}})
	if err != nil {
		t.Fatal(err)
	}
	log := &chownLog{}
	log.use(s)
	return s, root, log
}

func TestWriteGivesNewFilesAndDirectoriesToTheOwner(t *testing.T) {
	s, root, log := ownedStore(t)
	ctx := context.Background()
	// The sessions root, the session and the new parents; "workspace" (above
	// the sessions root) keeps its owner.
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "a/b/c.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
		t.Fatal(err)
	}
	want := []string{"sessions", sid, "a", "a/b", "a/b/" + writePrefix + "*"}
	if got := log.got(); !slices.Equal(got, want) {
		t.Fatalf("chown %v, want %v", got, want)
	}
	// Existing directories keep their owner; an overwrite gets a new file.
	log.names = nil
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "a/b/c.txt", Size: 1, Overwrite: true}, strings.NewReader("y")); err != nil {
		t.Fatal(err)
	}
	if got := log.got(); !slices.Equal(got, []string{"a/b/" + writePrefix + "*"}) {
		t.Fatalf("overwrite chown %v", got)
	}
	if _, err := os.Stat(filepath.Join(root, sid, "a/b/c.txt")); err != nil {
		t.Fatal(err)
	}
}

func TestOnyxWriteGivesTheRootAndNewDirectoriesToTheOwner(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	onyx := filepath.Join(dir, "onyx")
	s, err := New(Config{SessionsRoot: filepath.Join(dir, "sessions"), OnyxRoot: onyx, Owner: &Owner{UID: 1000, GID: 1001}})
	if err != nil {
		t.Fatal(err)
	}
	log := &chownLog{}
	log.use(s)
	spec := WriteSpec{Path: onyx + "/a/b.txt", Size: 1, Overwrite: true, MakeParents: true}
	if _, _, err := s.Write(context.Background(), "", spec, strings.NewReader("x")); err != nil {
		t.Fatal(err)
	}
	// So the sandbox user can delete what Onyx wrote.
	want := []string{"onyx", "a", "a/" + writePrefix + "*"}
	if got := log.got(); !slices.Equal(got, want) {
		t.Fatalf("chown %v, want %v", got, want)
	}
}

func TestUploadGivesTheFileAndItsDirectoryToTheOwner(t *testing.T) {
	s, _, log := ownedStore(t)
	if _, _, err := s.Upload(context.Background(), sid, UploadSpec{FileName: "r.pdf", Size: 2}, strings.NewReader("pd")); err != nil {
		t.Fatal(err)
	}
	want := []string{"sessions", sid, "attachments", "attachments/" + writePrefix + "*"}
	if got := log.got(); !slices.Equal(got, want) {
		t.Fatalf("chown %v, want %v", got, want)
	}
}

func TestRestoreGivesEveryMemberToTheOwner(t *testing.T) {
	s, root, log := ownedStore(t)
	ms := []member{
		{h: tar.Header{Typeflag: tar.TypeDir, Name: "work/", Mode: 0o755}},
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "work/d/f.txt"}, data: "x"},
	}
	if _, err := restore(s, sid, makeArchive(t, ms), RestoreSpec{}); err != nil {
		t.Fatal(err)
	}
	want := []string{"sessions", sid, "work", "work/d", "work/d/f.txt"}
	if got := log.got(); !slices.Equal(got, want) {
		t.Fatalf("chown %v, want %v", got, want)
	}
	if b, err := os.ReadFile(filepath.Join(root, sid, "work/d/f.txt")); err != nil || string(b) != "x" {
		t.Fatalf("restored %q %v", b, err)
	}
}

func TestOwnerFailureFailsTheCallAndLeavesNoFile(t *testing.T) {
	s, root, log := ownedStore(t)
	if err := os.MkdirAll(filepath.Join(root, sid), 0o755); err != nil {
		t.Fatal(err)
	}
	log.fail = true
	if _, _, err := s.Write(context.Background(), sid, WriteSpec{Path: "f.txt", Size: 1}, strings.NewReader("x")); !errors.Is(err, syscall.EPERM) {
		t.Fatalf("err = %v", err)
	}
	ents, err := os.ReadDir(filepath.Join(root, sid))
	if err != nil || len(ents) != 0 {
		t.Fatalf("left %v %v", ents, err)
	}
}

func TestNoOwnerChangesNothing(t *testing.T) {
	s, _ := newStore(t, Config{})
	s.chown = func(*os.File, string, int, int) error { t.Fatal("chown without an owner"); return nil }
	if _, _, err := s.Write(context.Background(), sid, WriteSpec{Path: "x/y.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
		t.Fatal(err)
	}
	if _, err := New(Config{Owner: &Owner{UID: -1}}); err == nil {
		t.Fatal("accepted a negative uid")
	}
}

// TestOwnerOnDisk needs root (the guest daemon runs as root).
func TestOwnerOnDisk(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	ws := filepath.Join(dir, "workspace")
	if err := os.Mkdir(ws, 0o755); err != nil {
		t.Fatal(err)
	}
	s, err := New(Config{SessionsRoot: filepath.Join(ws, "sessions"), Owner: &Owner{UID: 1000, GID: 1000}})
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "a/b.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
		t.Fatal(err)
	}
	if _, _, err := s.Upload(ctx, sid, UploadSpec{FileName: "u.txt", Size: 1}, strings.NewReader("u")); err != nil {
		t.Fatal(err)
	}
	owner := func(p string) (uint32, uint32) {
		fi, err := os.Lstat(p)
		if err != nil {
			t.Fatal(err)
		}
		st := fi.Sys().(*syscall.Stat_t)
		return st.Uid, st.Gid
	}
	for _, p := range []string{"sessions", "sessions/" + sid, "sessions/" + sid + "/a", "sessions/" + sid + "/a/b.txt",
		"sessions/" + sid + "/attachments", "sessions/" + sid + "/attachments/u.txt"} {
		if uid, gid := owner(filepath.Join(ws, p)); uid != 1000 || gid != 1000 {
			t.Errorf("%s owned by %d:%d", p, uid, gid)
		}
	}
	if uid, _ := owner(ws); uid != 0 {
		t.Errorf("workspace owned by %d; directories above the sessions root keep their owner", uid)
	}
}

func TestParseOwner(t *testing.T) {
	if o, err := ParseOwner(""); o != nil || err != nil {
		t.Fatalf("empty = %v %v", o, err)
	}
	if o, err := ParseOwner(DefaultOwner); err != nil || *o != (Owner{UID: 1000, GID: 1000}) {
		t.Fatalf("default = %v %v", o, err)
	}
	for _, bad := range []string{"1000", "a:b", "-1:0", "1000:", ":1000", "1:2:3", "4294967296:0"} {
		if _, err := ParseOwner(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}

func TestAFailedOwnerChangeLeavesNoNewDirectory(t *testing.T) {
	s, root, log := ownedStore(t)
	log.fail = true
	ctx := context.Background()
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "a/f.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err == nil {
		t.Fatal("write passed")
	}
	if _, err := os.Lstat(root); !os.IsNotExist(err) {
		t.Fatalf("sessions root left behind: %v", err)
	}
	// The retry makes and owns every directory.
	log.fail = false
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "a/f.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
		t.Fatal(err)
	}
	if got := log.got(); !slices.Equal(got, []string{"sessions", sid, "a", "a/" + writePrefix + "*"}) {
		t.Fatalf("chown %v", got)
	}

	log.names, log.fail = nil, true
	if _, _, err := s.Write(ctx, sid, WriteSpec{Path: "b/c/f.txt", Size: 1, MakeParents: true}, strings.NewReader("x")); err == nil {
		t.Fatal("write passed")
	}
	if _, err := os.Lstat(filepath.Join(root, sid, "b")); !os.IsNotExist(err) {
		t.Fatalf("parent left behind: %v", err)
	}
}

// The browser user cannot make a folder in a chat's directory, so the daemon
// makes downloads/ and lets the browser's group write in it.
func TestBrowserDownloads(t *testing.T) {
	s, err := New(Config{SessionsRoot: filepath.Join(t.TempDir(), "sessions")})
	if err != nil {
		t.Fatal(err)
	}
	self := &syscall.Credential{Uid: uint32(os.Getuid()), Gid: uint32(os.Getgid())}
	if err := s.BrowserDownloads("../x", self); !errors.Is(err, ErrInvalid) {
		t.Fatalf("bad id: %v", err)
	}
	for range 2 {
		if err := s.BrowserDownloads("chat-1", self); err != nil {
			t.Fatal(err)
		}
	}
	sd, _ := s.SessionDir("chat-1")
	fi, err := os.Lstat(filepath.Join(sd, "downloads"))
	if err != nil || !fi.IsDir() || fi.Mode().Perm() != 0o775 || fi.Sys().(*syscall.Stat_t).Gid != uint32(os.Getgid()) {
		t.Fatalf("downloads: %v %v", fi, err)
	}
	if err := os.Remove(filepath.Join(sd, "downloads")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(t.TempDir(), filepath.Join(sd, "downloads")); err != nil {
		t.Fatal(err)
	}
	if err := s.BrowserDownloads("chat-1", self); !errors.Is(err, ErrInvalid) {
		t.Fatalf("downloads link: %v", err)
	}
}

// A chat directory that its owner closed to other users keeps its mode, and
// the browser start fails: the browser could not save a download there.
func TestBrowserDownloadsChecksThatTheBrowserCanOpenTheFolder(t *testing.T) {
	// Only Linux can act as another user on one thread (openAsThread).
	if runtime.GOOS != "linux" || os.Geteuid() != 0 {
		t.Skip("needs Linux and root to act as the browser user")
	}
	tmp := t.TempDir()
	// The browser user must reach the sessions root, as in the VM.
	for d := tmp; d != filepath.Clean(os.TempDir()); d = filepath.Dir(d) {
		if err := os.Chmod(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	s, err := New(Config{SessionsRoot: filepath.Join(tmp, "sessions")})
	if err != nil {
		t.Fatal(err)
	}
	browser := &syscall.Credential{Uid: 900, Gid: 900}
	if err := s.BrowserDownloads("chat-1", browser); err != nil {
		t.Fatal(err)
	}
	sd, _ := s.SessionDir("chat-1")
	if err := errors.Join(os.Chown(sd, 1000, 1000), os.Chmod(sd, 0o700)); err != nil {
		t.Fatal(err)
	}
	if err := s.BrowserDownloads("chat-1", browser); !errors.Is(err, ErrInvalid) {
		t.Fatalf("a chat directory closed to the browser: %v", err)
	}
	if got := perm(t, sd); got != 0o700 {
		t.Fatalf("the chat directory is %v now", got)
	}
	if err := os.Chmod(sd, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := s.BrowserDownloads("chat-1", browser); err != nil {
		t.Fatal(err)
	}
}

func selfOwner() Owner { return Owner{UID: os.Getuid(), GID: os.Getgid()} }

func perm(t *testing.T, p string) fs.FileMode {
	t.Helper()
	fi, err := os.Lstat(p)
	if err != nil {
		t.Fatal(err)
	}
	return fi.Mode().Perm()
}

// A restore of the browser profile makes the session directory private
// before the first file appears, so no command can open a restored file.
func TestRestoreWithAnOwnerIsPrivateFromTheStart(t *testing.T) {
	s, root := newStore(t, Config{CaptureRoots: []string{"chrome"}})
	o := selfOwner()
	ms := []member{
		{h: tar.Header{Typeflag: tar.TypeDir, Name: "chrome/", Mode: 0o755}},
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "chrome/Cookies", Mode: 0o644}, data: "c"},
	}
	const profile = "profile-1"
	sd := filepath.Join(filepath.Dir(root), profile)
	var during fs.FileMode
	s.chown = func(f *os.File, name string, uid, gid int) error {
		if name == "chrome/Cookies" {
			dirs, _ := filepath.Glob(filepath.Join(filepath.Dir(root), adoptName(profile)+"*"))
			if len(dirs) == 1 {
				during = perm(t, dirs[0])
			}
		}
		return f.Chown(uid, gid)
	}
	if _, err := restore(s, profile, makeArchive(t, ms), RestoreSpec{Owner: &o}); err != nil {
		t.Fatal(err)
	}
	if during != 0o700 {
		t.Fatalf("the directory of the restore was %v while the restore wrote", during)
	}
	if got := perm(t, sd); got != 0o700 {
		t.Fatalf("session dir %v", got)
	}
	if got := perm(t, filepath.Join(sd, "chrome/Cookies")); got != 0o600 {
		t.Fatalf("cookies %v", got)
	}
}

func TestOwnSessionMakesAMissingSessionPrivate(t *testing.T) {
	s, root := newStore(t, Config{})
	o := selfOwner()
	if err := s.OwnSession("profile-1", o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	if got := perm(t, filepath.Join(filepath.Dir(root), "profile-1")); got != 0o700 {
		t.Fatalf("session dir %v", got)
	}
}

// A launch removes only the adoption leftovers of its own session. A
// session ID can hold "-", so the copy of session "a-b" also starts with
// the leftover prefix of session "a", and an adoption of "a-b" can be in
// progress.
func TestOwnSessionRemovesOnlyItsOwnAdoptLeftovers(t *testing.T) {
	s, _ := newStore(t, Config{})
	sessions := s.cfg.SessionsRoot
	own := filepath.Join(sessions, adoptPrefix+"a-0123456789abcdef")
	other := filepath.Join(sessions, adoptPrefix+"a-b-0123456789abcdef")
	if err := errors.Join(os.MkdirAll(own, 0o700), os.MkdirAll(other, 0o700)); err != nil {
		t.Fatal(err)
	}
	o := selfOwner()
	if err := s.OwnSession("a", o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(own); !os.IsNotExist(err) {
		t.Fatalf("the leftover of session a stayed: %v", err)
	}
	if _, err := os.Stat(other); err != nil {
		t.Fatalf("the copy of session a-b was removed: %v", err)
	}
}

func TestCopyOut(t *testing.T) {
	s, root := newStore(t, Config{})
	sd, err := s.SessionDir(sid)
	if err != nil {
		t.Fatal(err)
	}
	err = errors.Join(os.Mkdir(filepath.Join(sd, "d"), 0o755),
		os.WriteFile(filepath.Join(sd, "d", "a.txt"), []byte("aa"), 0o600),
		os.WriteFile(filepath.Join(sd, "a.txt"), []byte("b"), 0o644),
		os.WriteFile(filepath.Join(filepath.Dir(root), "other"), []byte("x"), 0o644),
		os.Symlink("../other", filepath.Join(sd, "out")))
	if err != nil {
		t.Fatal(err)
	}
	dst, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dst.Close() }()
	o := selfOwner()
	got, err := s.CopyOut(sid, []string{"d/a.txt", "/a.txt"}, 3, dst, &o, nil)
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(got, []string{"0/a.txt", "1/a.txt"}) {
		t.Fatalf("names %v", got)
	}
	if b, _ := fs.ReadFile(dst.FS(), "0/a.txt"); string(b) != "aa" {
		t.Fatalf("copy %q", b)
	}
	if fi, _ := dst.Stat("1/a.txt"); fi.Mode().Perm() != 0o600 {
		t.Fatalf("copy mode %v", fi.Mode())
	}
	for name, paths := range map[string][]string{"link out": {"out"}, "dotdot": {"../other"}, "dir": {"d"}, "none": nil} {
		if _, err := s.CopyOut(sid, paths, 10, dst, nil, nil); !errors.Is(err, ErrInvalid) {
			t.Fatalf("%s: %v", name, err)
		}
	}
	empty, _ := os.OpenRoot(t.TempDir())
	defer func() { _ = empty.Close() }()
	if _, err := s.CopyOut(sid, []string{"d/a.txt", "a.txt"}, 2, empty, nil, nil); !errors.Is(err, ErrLimit) {
		t.Fatalf("over the cap: %v", err)
	}
	if ents, _ := fs.ReadDir(empty.FS(), "."); len(ents) != 0 {
		t.Fatalf("copied %v before the cap check", ents)
	}
}

// A file that becomes shorter after the size check fails the copy, so no
// stage holds part of a file. A file that grows is cut at its checked size.
func TestCopyOutTakesOnlyWholeFiles(t *testing.T) {
	t.Cleanup(func() { copyOutChecked = nil })
	s, root := newStore(t, Config{})
	f := filepath.Join(root, "a.txt")
	for _, c := range []struct {
		name, after, want string
	}{{"shorter", "AB", ""}, {"longer", "ABCDEF", "ABCD"}} {
		t.Run(c.name, func(t *testing.T) {
			if err := os.WriteFile(f, []byte("ABCD"), 0o644); err != nil {
				t.Fatal(err)
			}
			copyOutChecked = func() {
				if err := os.WriteFile(f, []byte(c.after), 0o644); err != nil {
					t.Error(err)
				}
			}
			dst, err := os.OpenRoot(t.TempDir())
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = dst.Close() }()
			_, err = s.CopyOut(sid, []string{"a.txt"}, 10, dst, nil, nil)
			if c.want == "" {
				if err == nil {
					b, _ := fs.ReadFile(dst.FS(), "0/a.txt")
					t.Fatalf("a file that became shorter was copied as %q", b)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if b, _ := fs.ReadFile(dst.FS(), "0/a.txt"); string(b) != c.want {
				t.Fatalf("copy %q, want %q", b, c.want)
			}
		})
	}
}
