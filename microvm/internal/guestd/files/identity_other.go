//go:build !linux

package files

import (
	"errors"
	"os"
	"syscall"
)

var errNeedsLinux = errors.New("needs Linux")

func openAsThread(*syscall.Credential, func() (*os.File, error)) (*os.File, error) {
	return nil, errNeedsLinux
}

func exchange(*os.Root, string, string) error { return errNeedsLinux }

func changeTime(st *syscall.Stat_t) syscall.Timespec { return st.Ctimespec }

func openWriter(*os.Root) (string, error) { return "", errNeedsLinux }
