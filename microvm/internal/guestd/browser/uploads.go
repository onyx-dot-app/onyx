package browser

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"time"
)

// UploadMaxBytes caps the files of one upload: Playwright gives them to
// Chrome in one message. The API server and the service use the same cap.
const UploadMaxBytes = 50 << 20

const (
	uploadsName = "uploads"
	// A stage that the service did not take in this time is removed.
	stageMaxAge = 10 * time.Minute
)

// UploadsDir is where the daemon stages the files of an upload for the
// service (ONYX_BROWSER_UPLOADS).
func (b *Browser) UploadsDir() string {
	return filepath.Join(b.cfg.SocketDir, uploadsName)
}

// NewUploadStage makes a new directory in UploadsDir that only the browser
// user can open, and removes stages older than stageMaxAge. It returns the
// directory, opened as an os.Root, its path, and a function that removes
// it.
func (b *Browser) NewUploadStage() (stage *os.Root, dir string, remove func(), err error) {
	if err := b.makeSocketDir(); err != nil {
		return nil, "", nil, err
	}
	sock, err := os.OpenRoot(b.cfg.SocketDir)
	if err != nil {
		return nil, "", nil, err
	}
	defer func() { _ = sock.Close() }()
	if err := sock.Mkdir(uploadsName, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return nil, "", nil, err
	}
	// The browser user owns the socket dir, so it can put a link here; an
	// os.Root keeps every step inside the socket dir.
	up, err := sock.OpenRoot(uploadsName)
	if err != nil {
		return nil, "", nil, err
	}
	defer func() { _ = up.Close() }()
	if err := b.ownDir(up, "."); err != nil {
		return nil, "", nil, err
	}
	if ents, err := fs.ReadDir(up.FS(), "."); err == nil {
		for _, e := range ents {
			if fi, err := e.Info(); err == nil && time.Since(fi.ModTime()) > stageMaxAge {
				_ = up.RemoveAll(e.Name())
			}
		}
	}
	var r [16]byte
	_, _ = rand.Read(r[:])
	name := hex.EncodeToString(r[:])
	if err := up.Mkdir(name, 0o700); err != nil {
		return nil, "", nil, err
	}
	remove = func() { b.removeUploadStage(name) }
	if err := b.ownDir(up, name); err != nil {
		remove()
		return nil, "", nil, err
	}
	stage, err = up.OpenRoot(name)
	if err != nil {
		remove()
		return nil, "", nil, err
	}
	return stage, filepath.Join(b.UploadsDir(), name), remove, nil
}

// removeUploadStage removes one stage. It opens the uploads directory again
// through the socket dir, so it holds no handle between the stage and its
// removal, and a link that the browser user put there leads nowhere.
func (b *Browser) removeUploadStage(name string) {
	sock, err := os.OpenRoot(b.cfg.SocketDir)
	if err != nil {
		return
	}
	defer func() { _ = sock.Close() }()
	up, err := sock.OpenRoot(uploadsName)
	if err != nil {
		return
	}
	defer func() { _ = up.Close() }()
	_ = up.RemoveAll(name)
}

// ownDir gives the directory name in root to the browser user, through an
// open handle.
func (b *Browser) ownDir(root *os.Root, name string) error {
	c := b.cfg.Credential
	if c == nil {
		return nil
	}
	f, err := root.Open(name)
	if err != nil {
		return err
	}
	defer func() { _ = f.Close() }()
	return f.Chown(int(c.Uid), int(c.Gid))
}
