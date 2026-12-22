package browser

import (
	"context"
	"errors"
	"io"
	"io/fs"
	"net"
	"os"
	"syscall"
	"time"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser/browserframe"
)

func (b *Browser) accepts(ctx context.Context) bool {
	c, err := b.dialService(ctx)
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
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.run != nil && b.run.warm {
		return nil, errors.New("browser awaits a profile")
	}
	return b.dialService(ctx)
}

func (b *Browser) dialService(ctx context.Context) (net.Conn, error) {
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

// protocolTimeout bounds a protocol read when ctx has no deadline.
const protocolTimeout = 5 * time.Second

// ServiceProtocol asks the running service for the protocol that it speaks,
// so a daemon in an image with an older service reports that service's
// protocol. A service from before the protocol hello closes the connection
// with no answer: 0.
func (b *Browser) ServiceProtocol(ctx context.Context) (uint32, error) {
	c, err := b.dialService(ctx)
	if err != nil {
		return 0, err
	}
	defer func() { _ = c.Close() }()
	deadline, ok := ctx.Deadline()
	if !ok {
		deadline = time.Now().Add(protocolTimeout)
	}
	_ = c.SetDeadline(deadline)
	if err := browserframe.WriteJSON(c, map[string]string{"op": "protocol"}); err != nil {
		return 0, err
	}
	var reply struct {
		Protocol uint32 `json:"protocol"`
	}
	if err := browserframe.ReadJSON(c, &reply); err != nil {
		if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) || errors.Is(err, syscall.ECONNRESET) {
			return 0, nil
		}
		return 0, err
	}
	return reply.Protocol, nil
}
