//go:build linux

package files

import (
	"fmt"
	"os"
	"runtime"
	"syscall"

	"golang.org/x/sys/unix"
)

// openAsThread runs open on a new OS thread whose file system user, group
// and groups are c's, so the kernel checks c's permissions on each step of
// the path. setfsuid and setgroups change only the calling thread.
func openAsThread(c *syscall.Credential, open func() (*os.File, error)) (*os.File, error) {
	type result struct {
		f   *os.File
		err error
	}
	done := make(chan result, 1)
	go func() {
		// No UnlockOSThread: the runtime ends a locked thread when its
		// goroutine returns, so no other code runs with this identity.
		runtime.LockOSThread()
		gids := make([]int, len(c.Groups))
		for i, g := range c.Groups {
			gids[i] = int(g)
		}
		if err := unix.Setgroups(gids); err != nil {
			done <- result{err: fmt.Errorf("set the groups of the reader: %w", err)}
			return
		}
		_, _ = unix.SetfsgidRetGid(int(c.Gid))
		_, _ = unix.SetfsuidRetUid(int(c.Uid))
		// An invalid ID changes nothing and returns the current one.
		gid, _ := unix.SetfsgidRetGid(-1)
		uid, _ := unix.SetfsuidRetUid(-1)
		if uid != int(c.Uid) || gid != int(c.Gid) {
			done <- result{err: fmt.Errorf("cannot read as %d:%d", c.Uid, c.Gid)}
			return
		}
		f, err := open()
		done <- result{f: f, err: err}
	}()
	r := <-done
	return r.f, r.err
}

// exchange swaps the names a and b in dir in one step.
func exchange(dir *os.Root, a, b string) error {
	d, err := dir.Open(".")
	if err != nil {
		return err
	}
	defer func() { _ = d.Close() }()
	fd := int(d.Fd())
	if err := unix.Renameat2(fd, a, fd, b, unix.RENAME_EXCHANGE); err != nil {
		return &os.LinkError{Op: "exchange", Old: a, New: b, Err: err}
	}
	return nil
}

// changeTime is the inode change time, which a write through any handle
// moves and which no caller can set back.
func changeTime(st *syscall.Stat_t) syscall.Timespec { return st.Ctim }
