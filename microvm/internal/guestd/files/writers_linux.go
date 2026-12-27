//go:build linux

package files

import (
	"bufio"
	"errors"
	"io/fs"
	"os"
	"strconv"
	"strings"
	"syscall"
)

// fileKey names a file by its device and inode.
type fileKey struct{ dev, ino uint64 }

// treeFiles returns the path of each regular file of r by its file key.
func treeFiles(r *os.Root) (map[fileKey]string, error) {
	keys := map[fileKey]string{}
	err := fs.WalkDir(r.FS(), ".", func(p string, d fs.DirEntry, err error) error {
		if err == nil && d.Type().IsRegular() {
			var fi fs.FileInfo
			if fi, err = d.Info(); err == nil {
				st := fi.Sys().(*syscall.Stat_t)
				keys[fileKey{dev: st.Dev, ino: st.Ino}] = p
			}
		}
		if errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		return err
	})
	return keys, err
}

// openWriter returns a regular file of r that a process can still write
// through a file handle or a shared writable mapping, or "" when there is
// none. It reads each process in /proc. The adoption runs only in a root
// daemon, which can read all of them; a process that it cannot read is
// skipped.
func openWriter(r *os.Root) (string, error) {
	keys, err := treeFiles(r)
	if err != nil || len(keys) == 0 {
		return "", err
	}
	procs, err := os.ReadDir("/proc")
	if err != nil {
		return "", err
	}
	inodes := make(map[uint64]string, len(keys))
	for k, p := range keys {
		inodes[k.ino] = p
	}
	for _, e := range procs {
		if _, err := strconv.Atoi(e.Name()); err != nil {
			continue
		}
		dir := "/proc/" + e.Name()
		if p := fdWriter(dir, keys); p != "" {
			return p, nil
		}
		if p := mapWriter(dir, inodes); p != "" {
			return p, nil
		}
	}
	return "", nil
}

func fdWriter(dir string, keys map[fileKey]string) string {
	fds, err := os.ReadDir(dir + "/fd")
	if err != nil {
		return ""
	}
	for _, fd := range fds {
		var st syscall.Stat_t
		if syscall.Stat(dir+"/fd/"+fd.Name(), &st) != nil {
			continue
		}
		if p, ok := keys[fileKey{dev: st.Dev, ino: st.Ino}]; ok && fdWritable(dir+"/fdinfo/"+fd.Name()) {
			return p
		}
	}
	return ""
}

// fdWritable tells if the handle of a fdinfo file can write. A handle whose
// mode cannot be read counts as one that can, unless it closed.
func fdWritable(info string) bool {
	b, err := os.ReadFile(info)
	if err != nil {
		return !errors.Is(err, fs.ErrNotExist)
	}
	for line := range strings.SplitSeq(string(b), "\n") {
		if v, ok := strings.CutPrefix(line, "flags:"); ok {
			flags, err := strconv.ParseUint(strings.TrimSpace(v), 8, 64)
			return err != nil || flags&syscall.O_ACCMODE != syscall.O_RDONLY
		}
	}
	return true
}

// mapWriter finds a shared writable mapping of a file of the tree. It
// compares inodes only: on overlayfs the maps file gives the device of the
// lower file system. An inode of another file system with the same number
// only refuses an adoption that a retry can make.
func mapWriter(dir string, inodes map[uint64]string) string {
	f, err := os.Open(dir + "/maps")
	if err != nil {
		return ""
	}
	defer func() { _ = f.Close() }()
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		// address perms offset dev inode path
		fields := strings.Fields(sc.Text())
		if len(fields) < 5 || len(fields[1]) < 4 || fields[1][1] != 'w' || fields[1][3] != 's' {
			continue
		}
		ino, err := strconv.ParseUint(fields[4], 10, 64)
		if err != nil || ino == 0 {
			continue
		}
		if p, ok := inodes[ino]; ok {
			return p
		}
	}
	return ""
}
