package sysops

import (
	"fmt"
	"strings"
)

func mountedOn(mountinfo, mountPoint string, major, minor uint32) bool {
	want := fmt.Sprintf("%d:%d", major, minor)
	for _, line := range strings.Split(mountinfo, "\n") {
		f := strings.Fields(line)
		if len(f) >= 5 && f[2] == want && f[4] == mountPoint {
			return true
		}
	}
	return false
}
