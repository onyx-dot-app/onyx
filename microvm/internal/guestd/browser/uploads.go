package browser

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// UploadMaxBytes caps the files of one upload: Playwright gives them to
// Chrome in one message. The API server and the service use the same cap.
const UploadMaxBytes = 50 << 20

// UploadsMaxBytes caps the files of all stages that wait in UploadsDir, which
// is on the VM's runtime tmpfs: a stage waits until the service takes it or
// the sweep removes it.
const UploadsMaxBytes = 4 * UploadMaxBytes

// UploadMaxFiles caps the files of one upload, as the API server does.
const UploadMaxFiles = 20

// UploadsMaxEntries caps the files and directories of all stages that wait
// in UploadsDir. Empty files use no bytes, so UploadsMaxBytes alone does not
// limit how many entries wait, and each admission walks all of them.
const UploadsMaxEntries = 1024

// StageEntries is the number of entries in UploadsDir that a stage of files
// files can add: its chat folder, its folder, and a folder and a copy for
// each file.
func StageEntries(files int) int { return 2 + 2*files }

const (
	uploadsName = "uploads"
	// A stage that the service did not take in this time is removed.
	stageMaxAge = 10 * time.Minute
	// StageSweepInterval is how often the daemon removes old stages.
	StageSweepInterval = time.Minute
)

// UploadsDir is where the daemon stages the files of an upload for the
// service (ONYX_BROWSER_UPLOADS).
func (b *Browser) UploadsDir() string {
	return filepath.Join(b.cfg.SocketDir, uploadsName)
}

// NewUploadStage makes a new directory in UploadsDir/<chat> that only the
// browser user can open, and removes stages older than stageMaxAge. The
// service takes a stage only for the chat in its path. It returns the
// directory, opened as an os.Root, its path, and a function that removes
// it.
func (b *Browser) NewUploadStage(chat string) (stage *os.Root, dir string, remove func(), err error) {
	if chat == "" || chat == "." || chat == ".." || strings.ContainsAny(chat, "/\x00") {
		return nil, "", nil, fmt.Errorf("bad chat name %q", chat)
	}
	b.stages.Lock()
	defer b.stages.Unlock()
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
	removeOldStages(up)
	if err := up.Mkdir(chat, 0o700); err != nil && !errors.Is(err, fs.ErrExist) {
		return nil, "", nil, err
	}
	cr, err := up.OpenRoot(chat)
	if err != nil {
		return nil, "", nil, err
	}
	defer func() { _ = cr.Close() }()
	// The service removes the stages in it.
	if err := b.ownDir(cr, "."); err != nil {
		return nil, "", nil, err
	}
	var r [16]byte
	_, _ = rand.Read(r[:])
	name := hex.EncodeToString(r[:])
	if err := cr.Mkdir(name, 0o700); err != nil {
		return nil, "", nil, err
	}
	remove = func() { b.removeUploadStage(chat + "/" + name) }
	if err := b.ownDir(cr, name); err != nil {
		remove()
		return nil, "", nil, err
	}
	stage, err = cr.OpenRoot(name)
	if err != nil {
		remove()
		return nil, "", nil, err
	}
	return stage, filepath.Join(b.UploadsDir(), chat, name), remove, nil
}

// Room is what a new stage may hold.
type Room struct {
	// Bytes is UploadMaxBytes, or less when the waiting stages hold more
	// than UploadsMaxBytes minus that.
	Bytes int64
	// Entries is what the waiting stages leave of UploadsMaxEntries.
	Entries int
}

// UploadRoom returns the room of a new stage. The caller fills the stage and
// then calls release; until then, no other UploadRoom call returns, so two
// stages never use the same room.
func (b *Browser) UploadRoom() (room Room, release func()) {
	b.filling.Lock()
	b.removeOldUploadStages()
	bytes, entries := b.stagedUsage()
	return Room{
		Bytes:   max(0, min(UploadMaxBytes, UploadsMaxBytes-bytes)),
		Entries: max(0, UploadsMaxEntries-entries),
	}, b.filling.Unlock
}

// stagedUsage is the size of the files in UploadsDir and the number of its
// entries. It stops counting at UploadsMaxEntries.
func (b *Browser) stagedUsage() (total int64, entries int) {
	b.stages.Lock()
	defer b.stages.Unlock()
	sock, err := os.OpenRoot(b.cfg.SocketDir)
	if err != nil {
		return 0, 0
	}
	defer func() { _ = sock.Close() }()
	up, err := sock.OpenRoot(uploadsName)
	if err != nil {
		return 0, 0
	}
	defer func() { _ = up.Close() }()
	_ = fs.WalkDir(up.FS(), ".", func(p string, d fs.DirEntry, err error) error {
		if p == "." {
			return nil
		}
		entries++
		if entries >= UploadsMaxEntries {
			return fs.SkipAll
		}
		if err == nil && d.Type().IsRegular() {
			if fi, err := d.Info(); err == nil {
				total += fi.Size()
			}
		}
		return nil
	})
	return total, entries
}

// SweepUploadStages removes the stages older than stageMaxAge every
// interval until ctx ends, so a stage that no upload took goes in time
// also when no other upload comes.
func (b *Browser) SweepUploadStages(ctx context.Context, every time.Duration) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			b.removeOldUploadStages()
		}
	}
}

func (b *Browser) removeOldUploadStages() {
	b.stages.Lock()
	defer b.stages.Unlock()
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
	removeOldStages(up)
}

// removeOldStages removes the stages older than stageMaxAge, and the chat
// folders with no stage that are as old.
func removeOldStages(up *os.Root) {
	chats, err := fs.ReadDir(up.FS(), ".")
	if err != nil {
		return
	}
	for _, c := range chats {
		if !c.IsDir() {
			continue
		}
		stages, err := fs.ReadDir(up.FS(), c.Name())
		if err != nil {
			continue
		}
		left := 0
		for _, st := range stages {
			if fi, err := st.Info(); err == nil && time.Since(fi.ModTime()) > stageMaxAge {
				_ = up.RemoveAll(c.Name() + "/" + st.Name())
			} else {
				left++
			}
		}
		if fi, err := c.Info(); err == nil && left == 0 && time.Since(fi.ModTime()) > stageMaxAge {
			_ = up.Remove(c.Name())
		}
	}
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
