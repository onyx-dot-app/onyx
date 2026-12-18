package browser

import (
	"context"
	"errors"
	"io/fs"
	"net"
	"os"
)

func (b *Browser) accepts(ctx context.Context) bool {
	c, err := b.DialService(ctx)
	if err != nil {
		return false
	}
	_ = c.Close()
	return true
}

// prepareSocketDir makes the socket dir, owned by the browser user, and
// removes a stale socket.
func (b *Browser) prepareSocketDir() error {
	if err := b.makeSocketDir(); err != nil {
		return err
	}
	if err := os.Remove(b.SocketPath()); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// makeSocketDir makes the socket dir, owned by the browser user.
func (b *Browser) makeSocketDir() error {
	dir := b.cfg.SocketDir
	if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return err
	}
	if c := b.cfg.Credential; c != nil {
		return os.Lchown(dir, int(c.Uid), int(c.Gid))
	}
	return nil
}

// DialService connects to the service socket. It fails when no service
// listens, or when the listener does not run as the browser user.
func (b *Browser) DialService(ctx context.Context) (net.Conn, error) {
	var d net.Dialer
	c, err := d.DialContext(ctx, "unix", b.SocketPath())
	if err != nil {
		return nil, err
	}
	want := uint32(os.Geteuid())
	if b.cfg.Credential != nil {
		want = b.cfg.Credential.Uid
	}
	if err := checkPeerUID(c, want); err != nil {
		_ = c.Close()
		return nil, err
	}
	return c, nil
}
