//go:build linux

package files

import (
	"archive/tar"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
)

// legacySession makes a profile session that an older daemon left open to
// commands, as the command user 1000 when the test runs as root. It returns
// the sessions root and the path of its cookies.
func legacySession(t *testing.T) (string, string) {
	t.Helper()
	sessions := filepath.Join(t.TempDir(), "sessions")
	chrome := filepath.Join(sessions, sid, "chrome")
	cookies := filepath.Join(chrome, "Cookies")
	err := errors.Join(os.MkdirAll(chrome, 0o755), os.WriteFile(cookies, []byte("v1"), 0o644),
		os.Chmod(chrome, 0o777), os.Chmod(filepath.Dir(chrome), 0o755))
	if err == nil && os.Geteuid() == 0 {
		err = errors.Join(os.Chown(filepath.Dir(chrome), 1000, 1000), os.Chown(chrome, 1000, 1000), os.Chown(cookies, 1000, 1000))
	}
	if err != nil {
		t.Fatal(err)
	}
	return sessions, cookies
}

// TestAdoptionStopHelper runs in a child process of TestAdoptionSurvivesAStop,
// which kills it at a step of the adoption.
func TestAdoptionStopHelper(t *testing.T) {
	sessions := os.Getenv("ONYX_TEST_ADOPT_SESSIONS")
	if sessions == "" {
		t.Skip("runs only in TestAdoptionSurvivesAStop")
	}
	adoptStep = func(step string) {
		if step == os.Getenv("ONYX_TEST_ADOPT_STOP") {
			_ = syscall.Kill(os.Getpid(), syscall.SIGKILL)
			select {}
		}
	}
	s, err := New(Config{SessionsRoot: sessions})
	if err != nil {
		t.Fatal(err)
	}
	o := adoptOwner()
	t.Fatalf("not stopped: %v", s.OwnSession(sid, o.UID, o.GID))
}

// adoptOwner is the browser user of the adoption tests: as root, a user
// that is neither the daemon nor the old owner, so only a finished adoption
// gives it the profile.
func adoptOwner() Owner {
	if os.Geteuid() == 0 {
		return Owner{UID: 900, GID: 900}
	}
	return selfOwner()
}

func inode(t *testing.T, p string) (uint64, uint32) {
	t.Helper()
	fi, err := os.Lstat(p)
	if err != nil {
		t.Fatal(err)
	}
	st := fi.Sys().(*syscall.Stat_t)
	return st.Ino, st.Uid
}

// A daemon that stops at any step of an adoption leaves the old profile or
// its private copy at the session name, never nothing: the next launch
// keeps the sign-ins and removes what the stop left.
func TestAdoptionSurvivesAStop(t *testing.T) {
	for _, step := range []string{"copied", "exchanged"} {
		t.Run(step, func(t *testing.T) {
			sessions, cookies := legacySession(t)
			oldIno, _ := inode(t, cookies)
			cmd := exec.Command(os.Args[0], "-test.run=^TestAdoptionStopHelper$")
			cmd.Env = append(os.Environ(), "ONYX_TEST_ADOPT_SESSIONS="+sessions, "ONYX_TEST_ADOPT_STOP="+step)
			var ee *exec.ExitError
			if err := cmd.Run(); !errors.As(err, &ee) || ee.Sys().(syscall.WaitStatus).Signal() != syscall.SIGKILL {
				t.Fatalf("the helper was not stopped: %v", err)
			}
			if b, err := os.ReadFile(cookies); err != nil || string(b) != "v1" {
				t.Fatalf("after the stop the profile has cookies %q, %v", b, err)
			}
			// Before the swap the old file is in place; after it, the copy.
			stopIno, _ := inode(t, cookies)
			if swapped := stopIno != oldIno; swapped != (step == "exchanged") {
				t.Fatalf("after a stop at %s the copy is in place: %v", step, swapped)
			}
			s, err := New(Config{SessionsRoot: sessions})
			if err != nil {
				t.Fatal(err)
			}
			o := adoptOwner()
			if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
				t.Fatal(err)
			}
			// The next launch finishes the adoption: a new file that the
			// browser user owns. A copy that was swapped in already stays.
			// Without root the daemon is the browser user, and the closed old
			// tree is already private to it, so only root checks this.
			ino, uid := inode(t, cookies)
			if os.Geteuid() == 0 && (ino == oldIno || int(uid) != o.UID) {
				t.Fatalf("after the next launch the cookies are inode %d (old %d) of %d", ino, oldIno, uid)
			}
			if step == "exchanged" && ino != stopIno {
				t.Fatal("the next launch copied a private profile again")
			}
			if b, err := os.ReadFile(cookies); err != nil || string(b) != "v1" {
				t.Fatalf("cookies %q, %v", b, err)
			}
			if got := perm(t, filepath.Join(sessions, sid)); got != 0o700 {
				t.Fatalf("session dir %v", got)
			}
			if ents, _ := os.ReadDir(sessions); len(ents) != 1 || ents[0].Name() != sid {
				t.Fatalf("sessions root holds %v", ents)
			}
		})
	}
}

// writeFile writes b at the start of the file p through a new handle.
func writeFile(t *testing.T, p string, b string) {
	t.Helper()
	f, err := os.OpenFile(p, os.O_WRONLY, 0)
	if err == nil {
		_, err = f.WriteAt([]byte(b), 0)
		err = errors.Join(err, f.Close())
	}
	if err != nil {
		t.Fatal(err)
	}
}

// Before the copy, the old tree is closed to its old owner, so no file
// appears or moves in it. A write during the copy makes the copy go again,
// so Chrome never gets files from different times.
func TestAdoptionClosesTheOldTreeAndCopiesAgainAfterAWrite(t *testing.T) {
	t.Cleanup(func() { adoptStep = nil })
	sessions, cookies := legacySession(t)
	old := filepath.Join(sessions, sid)
	copies := 0
	adoptStep = func(step string) {
		if step != "copied" {
			return
		}
		copies++
		for p, want := range map[string]os.FileMode{old: 0o700, filepath.Join(old, "chrome"): 0o700} {
			fi, err := os.Lstat(p)
			if err != nil {
				t.Fatal(err)
			}
			if st := fi.Sys().(*syscall.Stat_t); fi.Mode().Perm() != want || int(st.Uid) != os.Geteuid() {
				t.Errorf("%s is %v of %d during the copy, want %v of the daemon user", p, fi.Mode().Perm(), st.Uid, want)
			}
		}
		if copies == 1 {
			writeFile(t, cookies, "v2")
		}
	}
	s, err := New(Config{SessionsRoot: sessions})
	if err != nil {
		t.Fatal(err)
	}
	o := adoptOwner()
	if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	if b, err := os.ReadFile(cookies); err != nil || string(b) != "v2" {
		t.Fatalf("cookies %q, %v: the copy is older than the profile", b, err)
	}
	if copies != 2 {
		t.Fatalf("%d copies, want 2", copies)
	}

	// A profile that changes during each copy is not taken.
	sessions, cookies = legacySession(t)
	writes := 0
	adoptStep = func(step string) {
		if step == "copied" {
			// New bytes each time: a write of the same bytes within one tick
			// of a coarse change-time clock is no change.
			writes++
			writeFile(t, cookies, fmt.Sprintf("w%d", writes))
		}
	}
	s, err = New(Config{SessionsRoot: sessions})
	if err != nil {
		t.Fatal(err)
	}
	if err := s.OwnSession(sid, o.UID, o.GID); !errors.Is(err, errAdoptChanged) {
		t.Fatalf("a profile that always changes: %v", err)
	}
	if ents, _ := os.ReadDir(sessions); len(ents) != 1 || ents[0].Name() != sid {
		t.Fatalf("sessions root holds %v", ents)
	}
}

// treeState is what an adoption that is refused must leave as it was: the
// inode, contents and mode of the old cookies, and the names in the
// sessions root.
func treeState(t *testing.T, sessions, cookies string) string {
	t.Helper()
	ino, uid := inode(t, cookies)
	b, err := os.ReadFile(cookies)
	if err != nil {
		t.Fatal(err)
	}
	ents, err := os.ReadDir(sessions)
	if err != nil {
		t.Fatal(err)
	}
	names := make([]string, len(ents))
	for i, e := range ents {
		names[i] = e.Name()
	}
	return fmt.Sprintf("%d %d %v %q %v", ino, uid, perm(t, cookies), b, names)
}

// A write through a handle that a process kept after the copy would be lost
// with the old files. So a profile that a process can still write is not
// adopted, and it stays as it was; once the writer is gone, the next launch
// adopts it.
func TestAdoptionRefusesAProfileThatAProcessCanWrite(t *testing.T) {
	t.Cleanup(func() { adoptStep = nil })
	o := adoptOwner()
	refused := func(t *testing.T, sessions, cookies string) {
		t.Helper()
		before := treeState(t, sessions, cookies)
		dirMode := perm(t, filepath.Dir(cookies))
		s, err := New(Config{SessionsRoot: sessions})
		if err != nil {
			t.Fatal(err)
		}
		if err := s.OwnSession(sid, o.UID, o.GID); !errors.Is(err, ErrInUse) {
			t.Fatalf("adoption with a writer: %v", err)
		}
		if after := treeState(t, sessions, cookies); after != before {
			t.Fatalf("the refused adoption changed the profile: %s, was %s", after, before)
		}
		if got := perm(t, filepath.Dir(cookies)); got != dirMode {
			t.Fatalf("the refused adoption closed the profile: %v, was %v", got, dirMode)
		}
	}
	adopts := func(t *testing.T, sessions, cookies string) {
		t.Helper()
		oldIno, _ := inode(t, cookies)
		s, err := New(Config{SessionsRoot: sessions})
		if err != nil {
			t.Fatal(err)
		}
		if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
			t.Fatal(err)
		}
		if ino, _ := inode(t, cookies); ino == oldIno {
			t.Fatal("the profile was not adopted")
		}
	}

	t.Run("handle", func(t *testing.T) {
		sessions, cookies := legacySession(t)
		kept, err := os.OpenFile(cookies, os.O_RDWR, 0)
		if err != nil {
			t.Fatal(err)
		}
		refused(t, sessions, cookies)
		if err := kept.Close(); err != nil {
			t.Fatal(err)
		}
		adopts(t, sessions, cookies)
	})

	t.Run("another process", func(t *testing.T) {
		sessions, cookies := legacySession(t)
		f, err := os.OpenFile(cookies, os.O_WRONLY, 0)
		if err != nil {
			t.Fatal(err)
		}
		cmd := exec.Command("sleep", "60")
		cmd.ExtraFiles = []*os.File{f}
		if err := errors.Join(cmd.Start(), f.Close()); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
		refused(t, sessions, cookies)
		if err := errors.Join(cmd.Process.Kill(), cmd.Wait()); err != nil && !strings.Contains(err.Error(), "killed") {
			t.Fatal(err)
		}
		adopts(t, sessions, cookies)
	})

	t.Run("shared mapping", func(t *testing.T) {
		sessions, cookies := legacySession(t)
		f, err := os.OpenFile(cookies, os.O_RDWR, 0)
		if err != nil {
			t.Fatal(err)
		}
		m, err := syscall.Mmap(int(f.Fd()), 0, 2, syscall.PROT_READ|syscall.PROT_WRITE, syscall.MAP_SHARED)
		if err := errors.Join(err, f.Close()); err != nil {
			t.Fatal(err)
		}
		refused(t, sessions, cookies)
		if err := syscall.Munmap(m); err != nil {
			t.Fatal(err)
		}
		adopts(t, sessions, cookies)
	})

	// A writer that appears after the first check is found before the swap.
	// The old tree stays at the session name, closed, with its files.
	t.Run("before the swap", func(t *testing.T) {
		sessions, cookies := legacySession(t)
		var kept *os.File
		adoptStep = func(step string) {
			if step == "copied" && kept == nil {
				var err error
				if kept, err = os.OpenFile(cookies, os.O_WRONLY, 0); err != nil {
					t.Fatal(err)
				}
			}
		}
		oldIno, _ := inode(t, cookies)
		s, err := New(Config{SessionsRoot: sessions})
		if err != nil {
			t.Fatal(err)
		}
		if err := s.OwnSession(sid, o.UID, o.GID); !errors.Is(err, ErrInUse) {
			t.Fatalf("adoption with a writer before the swap: %v", err)
		}
		adoptStep = nil
		if ino, _ := inode(t, cookies); ino != oldIno {
			t.Fatal("the copy was swapped in while a process could write the old profile")
		}
		if ents, _ := os.ReadDir(sessions); len(ents) != 1 || ents[0].Name() != sid {
			t.Fatalf("sessions root holds %v", ents)
		}
		if err := kept.Close(); err != nil {
			t.Fatal(err)
		}
		// Without root the daemon is the browser user, and the closed old
		// tree is already private to it. As root the browser user is
		// another user, so the closed tree is adopted again.
		if os.Geteuid() == 0 {
			adopts(t, sessions, cookies)
		} else if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
			t.Fatal(err)
		}
	})
}

// The upload broker reads as the command user: it never copies a chat file
// that the agent's commands cannot read.
func TestCopyOutReadsAsTheCommandUser(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	s, _ := newStore(t, Config{})
	sd, err := s.SessionDir(sid)
	if err != nil {
		t.Fatal(err)
	}
	file := func(name string, mode os.FileMode, uid, gid int) error {
		p := filepath.Join(sd, name)
		return errors.Join(os.WriteFile(p, []byte(name), mode), os.Chown(p, uid, gid), os.Chmod(p, mode))
	}
	err = errors.Join(file("mine.txt", 0o600, 1000, 1000), file("group.txt", 0o640, 0, 4242),
		file("root.txt", 0o600, 0, 0), os.Mkdir(filepath.Join(sd, "secret"), 0o700),
		file("secret/open.txt", 0o644, 0, 0))
	if err != nil {
		t.Fatal(err)
	}
	reader := &syscall.Credential{Uid: 1000, Gid: 1000, Groups: []uint32{4242}}
	newDst := func() *os.Root {
		dst, err := os.OpenRoot(t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = dst.Close() })
		return dst
	}
	if _, err := s.CopyOut(sid, []string{"mine.txt", "group.txt"}, 100, newDst(), nil, reader); err != nil {
		t.Fatalf("files that the command user can read: %v", err)
	}
	for _, p := range []string{"root.txt", "secret/open.txt"} {
		if _, err := s.CopyOut(sid, []string{p}, 100, newDst(), nil, reader); !errors.Is(err, ErrInvalid) {
			t.Fatalf("%s: %v", p, err)
		}
	}
	// The daemon's own reads stay root's.
	if _, err := os.ReadFile(filepath.Join(sd, "root.txt")); err != nil {
		t.Fatal(err)
	}
}

// A file with a second link outside the profile keeps its owner and mode:
// the adoption closes the profile's directories, not the files in them.
func TestAdoptionLeavesALinkedFileAlone(t *testing.T) {
	sessions, _ := legacySession(t)
	outside := filepath.Join(filepath.Dir(sessions), "chat-file")
	if err := os.WriteFile(outside, []byte("chat"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(outside, filepath.Join(sessions, sid, "chrome", "linked")); err != nil {
		t.Fatal(err)
	}
	before, err := os.Lstat(outside)
	if err != nil {
		t.Fatal(err)
	}
	s, err := New(Config{SessionsRoot: sessions})
	if err != nil {
		t.Fatal(err)
	}
	o := adoptOwner()
	if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	after, err := os.Lstat(outside)
	if err != nil {
		t.Fatal(err)
	}
	b, a := before.Sys().(*syscall.Stat_t), after.Sys().(*syscall.Stat_t)
	if after.Mode().Perm() != before.Mode().Perm() || a.Uid != b.Uid || a.Gid != b.Gid {
		t.Fatalf("chat file is %v %d:%d after the adoption, want %v %d:%d",
			after.Mode().Perm(), a.Uid, a.Gid, before.Mode().Perm(), b.Uid, b.Gid)
	}
}

// When the browser takes the profile session, a command that prepared it
// must not reach what Chrome writes later: links and FIFOs go, and all is
// closed to other users. It needs root to give files to another user.
func TestOwnSession(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("needs root")
	}
	dir := t.TempDir()
	outside := filepath.Join(dir, "outside")
	s, err := New(Config{SessionsRoot: filepath.Join(dir, "sessions")})
	if err != nil {
		t.Fatal(err)
	}
	sd, err := s.SessionDir("sbx")
	if err != nil {
		t.Fatal(err)
	}
	chrome := filepath.Join(sd, "chrome")
	cookies := filepath.Join(chrome, "Cookies")
	err = errors.Join(os.WriteFile(outside, nil, 0o644), os.Mkdir(chrome, 0o755),
		os.Symlink(outside, filepath.Join(chrome, "link")), os.Link(outside, filepath.Join(chrome, "hard")),
		syscall.Mkfifo(filepath.Join(chrome, "fifo"), 0o644),
		os.WriteFile(cookies, []byte("old"), 0o644), os.Chown(cookies, 1000, 1000))
	if err != nil {
		t.Fatal(err)
	}
	if err := s.OwnSession("sbx", 4242, 4343); err != nil {
		t.Fatal(err)
	}
	for p, want := range map[string]fs.FileMode{sd: 0o700, chrome: 0o700, cookies: 0o600} {
		fi, err := os.Lstat(p)
		if err != nil {
			t.Fatal(err)
		}
		if st := fi.Sys().(*syscall.Stat_t); st.Uid != 4242 || st.Gid != 4343 || fi.Mode().Perm() != want {
			t.Fatalf("%s: %d:%d %v, want 4242:4343 %v", p, st.Uid, st.Gid, fi.Mode(), want)
		}
	}
	for _, name := range []string{"link", "hard", "fifo"} {
		if _, err := os.Lstat(filepath.Join(chrome, name)); !os.IsNotExist(err) {
			t.Fatalf("%s stayed: %v", name, err)
		}
	}
	if fi, _ := os.Stat(outside); fi.Sys().(*syscall.Stat_t).Uid != 0 {
		t.Fatal("OwnSession followed a link out of the session")
	}
}

// A profile session that commands could open (an older daemon made it) is
// copied into a private tree: a handle that a command kept on a profile file
// no longer reaches what Chrome writes. Links, special files and files with
// a second link do not go to the copy.
func TestOwnSessionReplacesASessionThatWasOpen(t *testing.T) {
	s, root := newStore(t, Config{})
	sd, err := s.SessionDir(sid)
	if err != nil {
		t.Fatal(err)
	}
	outside := filepath.Join(filepath.Dir(filepath.Dir(root)), "outside")
	chrome := filepath.Join(sd, "chrome")
	err = errors.Join(os.WriteFile(outside, []byte("o"), 0o644), os.Mkdir(chrome, 0o755),
		os.WriteFile(filepath.Join(chrome, "Cookies"), []byte("old"), 0o644),
		os.WriteFile(filepath.Join(chrome, "run.sh"), nil, 0o755),
		os.Symlink(outside, filepath.Join(chrome, "link")), os.Link(outside, filepath.Join(chrome, "hard")),
		syscall.Mkfifo(filepath.Join(chrome, "fifo"), 0o644))
	if err != nil {
		t.Fatal(err)
	}
	kept, err := os.Open(filepath.Join(chrome, "Cookies"))
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = kept.Close() }()
	o := selfOwner()
	if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(chrome, "Cookies"), "new")
	if b, err := io.ReadAll(kept); err != nil || string(b) != "old" {
		t.Fatalf("a kept handle reads %q %v: it reaches the profile", b, err)
	}
	for p, want := range map[string]fs.FileMode{sd: 0o700, chrome: 0o700, filepath.Join(chrome, "Cookies"): 0o600, filepath.Join(chrome, "run.sh"): 0o700} {
		if got := perm(t, p); got != want {
			t.Fatalf("%s: %v, want %v", p, got, want)
		}
	}
	for _, name := range []string{"link", "hard", "fifo"} {
		if _, err := os.Lstat(filepath.Join(chrome, name)); !os.IsNotExist(err) {
			t.Fatalf("%s stayed: %v", name, err)
		}
	}
	if b, _ := os.ReadFile(outside); string(b) != "o" {
		t.Fatal("the outside file changed")
	}
	ents, _ := os.ReadDir(filepath.Dir(root))
	if len(ents) != 1 || ents[0].Name() != sid {
		t.Fatalf("sessions root holds %v", ents)
	}
	// A private session stays as it is: no second copy.
	before, _ := os.Stat(filepath.Join(chrome, "Cookies"))
	if err := s.OwnSession(sid, o.UID, o.GID); err != nil {
		t.Fatal(err)
	}
	if after, _ := os.Stat(filepath.Join(chrome, "Cookies")); !os.SameFile(before, after) {
		t.Fatal("a private session was copied again")
	}
}

// A profile restore that the checks refuse leaves a session that an older
// daemon left open as it was: the adoption comes only after the checks.
func TestARejectedRestoreLeavesALegacySessionAsItWas(t *testing.T) {
	sessions, cookies := legacySession(t)
	s, err := New(Config{SessionsRoot: sessions, CaptureRoots: []string{"chrome"}})
	if err != nil {
		t.Fatal(err)
	}
	sd := filepath.Join(sessions, sid)
	before, err := os.Stat(cookies)
	if err != nil {
		t.Fatal(err)
	}
	beforeMode := perm(t, sd)
	o := selfOwner()
	bad := makeArchive(t, []member{
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "chrome/Cookies", Mode: 0o600}, data: "new"},
		{h: tar.Header{Typeflag: tar.TypeSymlink, Name: "chrome/link", Linkname: "/etc/passwd"}},
	})
	if _, err := restore(s, sid, bad, RestoreSpec{Owner: &o}); !errors.Is(err, ErrArchive) {
		t.Fatalf("a link in the archive: %v", err)
	}
	after, err := os.Stat(cookies)
	if err != nil || !os.SameFile(before, after) {
		t.Fatalf("the rejected restore replaced the profile: %v", err)
	}
	if got := perm(t, sd); got != beforeMode {
		t.Fatalf("session dir %v, was %v", got, beforeMode)
	}
	if ents, _ := os.ReadDir(sessions); len(ents) != 1 || ents[0].Name() != sid {
		t.Fatalf("sessions root holds %v", ents)
	}

	good := makeArchive(t, []member{
		{h: tar.Header{Typeflag: tar.TypeDir, Name: "chrome/", Mode: 0o755}},
		{h: tar.Header{Typeflag: tar.TypeReg, Name: "chrome/Cookies", Mode: 0o644}, data: "new"},
	})
	if _, err := restore(s, sid, good, RestoreSpec{Owner: &o}); err != nil {
		t.Fatal(err)
	}
	if b, err := os.ReadFile(cookies); err != nil || string(b) != "new" {
		t.Fatalf("cookies %q, %v", b, err)
	}
	for p, want := range map[string]fs.FileMode{sd: 0o700, cookies: 0o600} {
		if got := perm(t, p); got != want {
			t.Fatalf("%s: %v, want %v", p, got, want)
		}
	}
	if ents, _ := os.ReadDir(sessions); len(ents) != 1 || ents[0].Name() != sid {
		t.Fatalf("sessions root holds %v", ents)
	}
	if ents, _ := os.ReadDir(sd); len(ents) != 1 || ents[0].Name() != "chrome" {
		t.Fatalf("session holds %v", ents)
	}
}

// A write of the same size within one tick of a coarse change-time clock
// keeps the inode, size and change time of the file. The copy must still
// see that the bytes changed.
func TestSameFilesSeesAWriteThatKeepsTheChangeTime(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "Cookies"), []byte("v1"), 0o600); err != nil {
		t.Fatal(err)
	}
	src, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = src.Close() }()
	dst, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = dst.Close() }()
	_, sum, err := copyPrivate(src, dst, "Cookies")
	if err != nil {
		t.Fatal(err)
	}
	writeFile(t, filepath.Join(dir, "Cookies"), "v2")
	// The state that a coarse clock shows after the write.
	fi, err := src.Lstat("Cookies")
	if err != nil {
		t.Fatal(err)
	}
	st := fi.Sys().(*syscall.Stat_t)
	c := copiedFile{path: "Cookies", ino: st.Ino, ctime: changeTime(st), size: fi.Size(), sum: sum}
	if err := sameFiles(src, []copiedFile{c}); !errors.Is(err, errAdoptChanged) {
		t.Fatalf("sameFiles after a same-size write with an unchanged change time: %v", err)
	}
}
