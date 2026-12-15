//go:build !linux

package browser

import "net"

func checkPeerUID(net.Conn, uint32) error { return nil }
