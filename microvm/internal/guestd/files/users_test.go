package files

import (
	"archive/tar"
	"context"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
)

const browserID = 900

// fakeOwners records the owners that the store gives, by inode, so the
// tests run without root.
type fakeOwners struct {
	mu sync.Mutex
	m  map[[2]uint64][2]int
}

func (f *fakeOwners) use(s *Store) {
	s.chown = func(file *os.File, _ string, uid, gid int) error {
		fi, err := file.Stat()
		if err == nil {
			f.set(fi, uid, gid)
		}
		return err
	}
	s.uidOf = func(fi fs.FileInfo) int {
		uid, _ := f.get(fi)
		return uid
	}
}

func (f *fakeOwners) set(fi fs.FileInfo, uid, gid int) {
	st := fi.Sys().(*syscall.Stat_t)
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.m == nil {
		f.m = map[[2]uint64][2]int{}
	}
	f.m[[2]uint64{uint64(st.Dev), st.Ino}] = [2]int{uid, gid} //nolint:unconvert // Dev is int32 on darwin
}

func (f *fakeOwners) get(fi fs.FileInfo) (int, int) {
	st := fi.Sys().(*syscall.Stat_t)
	f.mu.Lock()
	defer f.mu.Unlock()
	if o, ok := f.m[[2]uint64{uint64(st.Dev), st.Ino}]; ok { //nolint:unconvert // Dev is int32 on darwin
		return o[0], o[1]
	}
	return int(st.Uid), int(st.Gid)
}

// check fails unless path has the owner uid:gid and the mode.
func (f *fakeOwners) check(t *testing.T, path string, uid, gid int, mode fs.FileMode) {
	t.Helper()
	fi, err := os.Lstat(path)
	if err != nil {
		t.Fatal(err)
	}
	gu, gg := f.get(fi)
	if gu != uid || gg != gid || fi.Mode()&(fs.ModePerm|fs.ModeSetgid|fs.ModeSticky) != mode {
		t.Fatalf("%s: %d:%d %v, want %d:%d %v", path, gu, gg, fi.Mode(), uid, gid, mode)
	}
}

type userStore struct {
	*Store
	dir      string
	sessions string
	onyx     string
	homes    string
	state    string
	etc      string
	owners   *fakeOwners
}

// newUserStore returns a store with session users in dir. A restarted
// daemon passes the owners of the earlier store.
func newUserStore(t *testing.T, dir string, browser bool, owners ...*fakeOwners) *userStore {
	t.Helper()
	u := &userStore{dir: dir, sessions: filepath.Join(dir, "workspaces"), onyx: filepath.Join(dir, "onyx"),
		homes: filepath.Join(dir, "homes"), state: filepath.Join(dir, "run", "session-uids"), etc: filepath.Join(dir, "etc"),
		owners: &fakeOwners{}}
	if len(owners) > 0 {
		u.owners = owners[0]
	}
	for _, f := range []string{"passwd", "group"} {
		if err := os.MkdirAll(u.etc, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(u.etc, f), nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	su := &SessionUsers{FirstUID: DefaultFirstSessionUID, HomesRoot: u.homes, StateFile: u.state, Etc: u.etc}
	if browser {
		su.Browser = &Owner{UID: browserID, GID: browserID}
	}
	s, err := New(Config{SessionsRoot: u.sessions, OnyxRoot: u.onyx, Owner: &Owner{UID: 1000, GID: 1000}, SessionUsers: su})
	if err != nil {
		t.Fatal(err)
	}
	u.Store = s
	u.owners.use(s)
	return u
}

func (u *userStore) write(t *testing.T, session, p string) {
	t.Helper()
	if _, _, err := u.Write(context.Background(), session, WriteSpec{Path: p, Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
		t.Fatalf("write %s %s: %v", session, p, err)
	}
}

func TestEachSessionGetsItsOwnUser(t *testing.T) {
	u := newUserStore(t, t.TempDir(), true)
	u.write(t, "a", "x/y.txt")
	if _, _, err := u.Upload(context.Background(), "b", UploadSpec{FileName: "r.pdf", Size: 2}, strings.NewReader("pd")); err != nil {
		t.Fatal(err)
	}
	u.owners.check(t, u.sessions, os.Getuid(), os.Getgid(), 0o711)
	u.owners.check(t, filepath.Join(u.sessions, "a"), 20000, browserID, 0o750)
	u.owners.check(t, filepath.Join(u.sessions, "a", "downloads"), 20000, browserID, fs.ModeSetgid|0o770)
	u.owners.check(t, filepath.Join(u.sessions, "a", "x"), 20000, 20000, 0o755)
	u.owners.check(t, filepath.Join(u.sessions, "a", "x", "y.txt"), 20000, 20000, 0o644)
	u.owners.check(t, filepath.Join(u.sessions, "b"), 20001, browserID, 0o750)
	u.owners.check(t, filepath.Join(u.sessions, "b", "attachments", "r.pdf"), 20001, 20001, 0o644)

	cu, err := u.CommandUser("a")
	if err != nil || *cu != (SessionUser{UID: 20000, Name: "onyx-20000", Home: filepath.Join(u.homes, "20000")}) {
		t.Fatalf("command user: %+v %v", cu, err)
	}
	u.owners.check(t, u.homes, os.Getuid(), os.Getgid(), 0o711)
	u.owners.check(t, cu.Home, 20000, 20000, 0o700)
	if cu, err := u.CommandUser("c"); err != nil || cu.UID != 20002 {
		t.Fatalf("command user of a new session: %+v %v", cu, err)
	}
	passwd, _ := os.ReadFile(filepath.Join(u.etc, "passwd"))
	group, _ := os.ReadFile(filepath.Join(u.etc, "group"))
	if !strings.HasPrefix(string(passwd), "onyx-20000:x:20000:20000::"+filepath.Join(u.homes, "20000")+":/bin/bash\n") ||
		!strings.HasPrefix(string(group), "onyx-20000:x:20000:\n") {
		t.Fatalf("passwd %q group %q", passwd, group)
	}
	// A container restart resets /etc and keeps the sessions: the next
	// command adds the entries again, once.
	for _, f := range []string{"passwd", "group"} {
		if err := os.WriteFile(filepath.Join(u.etc, f), nil, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for range 2 {
		if _, err := u.CommandUser("a"); err != nil {
			t.Fatal(err)
		}
	}
	passwd, _ = os.ReadFile(filepath.Join(u.etc, "passwd"))
	group, _ = os.ReadFile(filepath.Join(u.etc, "group"))
	if strings.Count(string(passwd), "onyx-20000:") != 1 || strings.Count(string(group), "onyx-20000:") != 1 {
		t.Fatalf("after a restart: passwd %q group %q", passwd, group)
	}
}

func TestSessionsWithoutABrowserAreClosed(t *testing.T) {
	u := newUserStore(t, t.TempDir(), false)
	u.write(t, "a", "f.txt")
	u.owners.check(t, filepath.Join(u.sessions, "a"), 20000, 20000, 0o700)
	if _, err := os.Lstat(filepath.Join(u.sessions, "a", "downloads")); !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("downloads without a browser: %v", err)
	}
}

// The browser profile session belongs to the browser user: no command may
// run there.
func TestCommandUserRefusesASessionOfAnotherUser(t *testing.T) {
	u := newUserStore(t, t.TempDir(), true)
	if err := os.MkdirAll(filepath.Join(u.sessions, "profile"), 0o700); err != nil {
		t.Fatal(err)
	}
	fi, err := os.Lstat(filepath.Join(u.sessions, "profile"))
	if err != nil {
		t.Fatal(err)
	}
	u.owners.set(fi, browserID, browserID)
	if _, err := u.CommandUser("profile"); !errors.Is(err, ErrInvalid) {
		t.Fatalf("command user of the profile session: %v", err)
	}
}

// A restarted daemon never gives a uid of this boot again, also the uid of a
// session that was deleted.
func TestSessionUIDsSurviveARestart(t *testing.T) {
	dir := t.TempDir()
	first := newUserStore(t, dir, true)
	first.write(t, "a", "f")
	first.write(t, "b", "f")
	if err := os.RemoveAll(filepath.Join(first.sessions, "b")); err != nil {
		t.Fatal(err)
	}
	restarted := newUserStore(t, dir, true, first.owners)
	restarted.write(t, "c", "f")
	restarted.owners.check(t, filepath.Join(dir, "workspaces", "c"), 20002, browserID, 0o750)

	if err := os.Remove(first.state); err != nil {
		t.Fatal(err)
	}
	scanned := newUserStore(t, dir, true, first.owners)
	scanned.write(t, "d", "f")
	scanned.owners.check(t, filepath.Join(dir, "workspaces", "d"), 20003, browserID, 0o750)
}

func TestRestoreGivesTheSessionUserAndRemakesDownloads(t *testing.T) {
	u := newUserStore(t, t.TempDir(), true)
	ms := []member{
		{h: tar.Header{Typeflag: tar.TypeDir, Name: "downloads/", Mode: 0o755}},
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "downloads/a.txt", Mode: 0o644}, data: "x"},
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "work/d/f.txt", Mode: 0o644}, data: "x"},
	}
	if _, err := restore(u.Store, sid, makeArchive(t, ms), RestoreSpec{Roots: []string{"downloads", "work"}}); err != nil {
		t.Fatal(err)
	}
	s := filepath.Join(u.sessions, sid)
	u.owners.check(t, s, 20000, browserID, 0o750)
	u.owners.check(t, filepath.Join(s, "work", "d", "f.txt"), 20000, 20000, 0o644)
	u.owners.check(t, filepath.Join(s, "downloads"), 20000, browserID, fs.ModeSetgid|0o770)
	u.owners.check(t, filepath.Join(s, "downloads", "a.txt"), 20000, 20000, 0o644)
}

func TestToolResultsBelongToTheSession(t *testing.T) {
	u := newUserStore(t, t.TempDir(), true)
	u.write(t, "", filepath.Join(u.onyx, "tool-results", sid, "m1_call.txt"))
	u.write(t, "", filepath.Join(u.onyx, "tool-results", sid, "deep", "f.txt"))
	u.owners.check(t, u.onyx, os.Getuid(), os.Getgid(), 0o711)
	u.owners.check(t, filepath.Join(u.onyx, "tool-results"), os.Getuid(), os.Getgid(), 0o711)
	results := filepath.Join(u.onyx, "tool-results", sid)
	u.owners.check(t, results, 20000, 20000, 0o700)
	u.owners.check(t, filepath.Join(results, "m1_call.txt"), 20000, 20000, 0o644)
	u.owners.check(t, filepath.Join(results, "deep", "f.txt"), 20000, 20000, 0o644)
	if cu, err := u.CommandUser(sid); err != nil || cu.UID != 20000 {
		t.Fatalf("the tool results and the session have other users: %+v %v", cu, err)
	}
	u.write(t, "", filepath.Join(u.onyx, "tool-results", "loose.txt"))
	u.owners.check(t, filepath.Join(u.onyx, "tool-results", "loose.txt"), os.Getuid(), os.Getgid(), 0o644)
	if _, err := os.Lstat(filepath.Join(u.sessions, "loose.txt")); !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("a file in tool-results made a session: %v", err)
	}
	u.write(t, "", filepath.Join(u.onyx, "renders", "r1", "source.docx"))
	u.owners.check(t, filepath.Join(u.onyx, "renders", "r1", "source.docx"), 1000, 1000, 0o644)
	_, _, err := u.Write(context.Background(), "", WriteSpec{Path: filepath.Join(u.onyx, "tool-results", ".bad", "f"), Size: 1, MakeParents: true}, strings.NewReader("x"))
	if !errors.Is(err, ErrInvalid) {
		t.Fatalf("tool results of a bad session ID: %v", err)
	}
}

func TestSessionUsersConfig(t *testing.T) {
	for _, first := range []int{0, -1, 65534 - MaxSessionUsers + 1, math.MaxInt} {
		if _, err := New(Config{SessionUsers: &SessionUsers{FirstUID: first}}); err == nil {
			t.Errorf("first uid %d: no error", first)
		}
	}
	// A session uid must never be the browser user's.
	if _, err := New(Config{SessionUsers: &SessionUsers{FirstUID: 500, Browser: &Owner{UID: browserID, GID: browserID}}}); err == nil {
		t.Error("a session range with the browser user: no error")
	}
	s, err := New(Config{SessionUsers: &SessionUsers{FirstUID: DefaultFirstSessionUID}})
	if err != nil || s.cfg.SessionUsers.HomesRoot != DefaultHomesRoot {
		t.Fatalf("defaults: %+v %v", s.cfg.SessionUsers, err)
	}
}

// Concurrent first calls on a new session never see it before it has its
// user: none of them may find the daemon's uid on it.
func TestConcurrentFirstOpensSeeTheSessionUser(t *testing.T) {
	for round := 0; round < 50; round++ {
		u := newUserStore(t, t.TempDir(), true)
		var wg sync.WaitGroup
		errs := make(chan error, 32)
		for range 16 {
			wg.Go(func() {
				if _, err := u.CommandUser("a"); err != nil {
					errs <- err
				}
			})
		}
		for i := range 8 {
			wg.Go(func() {
				name := filepath.Join(u.onyx, "tool-results", "a", fmt.Sprintf("f%d.txt", i))
				if _, _, err := u.Write(context.Background(), "", WriteSpec{Path: name, Size: 1, MakeParents: true}, strings.NewReader("x")); err != nil {
					errs <- err
				}
			})
		}
		wg.Wait()
		close(errs)
		for err := range errs {
			t.Fatalf("round %d: %v", round, err)
		}
		cu, err := u.CommandUser("a")
		if err != nil {
			t.Fatal(err)
		}
		u.owners.check(t, cu.Home, cu.UID, cu.UID, 0o700)
		for i := range 8 {
			u.owners.check(t, filepath.Join(u.onyx, "tool-results", "a", fmt.Sprintf("f%d.txt", i)), cu.UID, cu.UID, 0o644)
		}
	}
}

// BrowserChat makes a missing chat with its downloads folder, and puts back
// a downloads folder that a failed setup or a command removed.
func TestBrowserChatMakesAndRepairsDownloads(t *testing.T) {
	u := newUserStore(t, t.TempDir(), true)
	if err := u.BrowserChat("c"); err != nil {
		t.Fatal(err)
	}
	downloads := filepath.Join(u.sessions, "c", "downloads")
	u.owners.check(t, downloads, 20000, browserID, fs.ModeSetgid|0o770)
	if err := os.Remove(downloads); err != nil {
		t.Fatal(err)
	}
	if err := u.BrowserChat("c"); err != nil {
		t.Fatal(err)
	}
	u.owners.check(t, downloads, 20000, browserID, fs.ModeSetgid|0o770)
}
