//go:build linux

package guestlog

import (
	"os"

	"golang.org/x/sys/unix"
)

func punchHole(fh *os.File, end int64) error {
	return unix.Fallocate(int(fh.Fd()), unix.FALLOC_FL_PUNCH_HOLE|unix.FALLOC_FL_KEEP_SIZE, 0, end)
}
