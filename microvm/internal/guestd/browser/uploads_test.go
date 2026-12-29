package browser

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// openUnder lists the files in dir that this process has open. The total
// number of handles is no measure: those of an earlier test can close late.
func openUnder(t *testing.T, dir string) []string {
	t.Helper()
	ents, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Skip("no /proc/self/fd")
	}
	// The kernel names each file by its absolute path without symbolic links.
	dir, err = filepath.Abs(dir)
	if err != nil {
		t.Fatal(err)
	}
	dir, err = filepath.EvalSymlinks(dir)
	if err != nil {
		t.Fatal(err)
	}
	var open []string
	for _, ent := range ents {
		// A handle that closed since the listing has no target.
		target, err := os.Readlink(filepath.Join("/proc/self/fd", ent.Name()))
		if err == nil && (target == dir || strings.HasPrefix(target, dir+"/")) {
			open = append(open, target)
		}
	}
	return open
}

// A stage that the caller keeps and removes later holds no directory handle
// in between.
func TestUploadStageKeepsNoHandle(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	for range 5 {
		stage, dir, remove, err := b.NewUploadStage("chat-1")
		if err != nil {
			t.Fatal(err)
		}
		_ = stage.Close()
		if _, err := os.Stat(dir); err != nil {
			t.Fatalf("stage gone before remove: %v", err)
		}
		remove()
		if _, err := os.Stat(dir); !os.IsNotExist(err) {
			t.Fatalf("stage stayed after remove: %v", err)
		}
	}
	stage, _, _, err := b.NewUploadStage("chat-1")
	if err != nil {
		t.Fatal(err)
	}
	if len(openUnder(t, b.cfg.SocketDir)) == 0 {
		t.Fatal("the check does not see the handle of an open stage")
	}
	_ = stage.Close()
	if open := openUnder(t, b.cfg.SocketDir); len(open) != 0 {
		t.Fatalf("open handles %v, want none", open)
	}
}

// Each stage is in the folder of its chat, so the service can refuse a
// stage of another chat. Old stages and empty old chat folders go.
func TestUploadStagesArePerChat(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	for _, bad := range []string{"", ".", "..", "a/b"} {
		if _, _, _, err := b.NewUploadStage(bad); err == nil {
			t.Fatalf("chat %q: no error", bad)
		}
	}
	stage, dir, _, err := b.NewUploadStage("chat-1")
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	if want := filepath.Join(b.UploadsDir(), "chat-1"); filepath.Dir(dir) != want {
		t.Fatalf("stage %s, want one in %s", dir, want)
	}
	old := time.Now().Add(-2 * stageMaxAge)
	oldChat := filepath.Join(b.UploadsDir(), "chat-old")
	if err := errors.Join(os.Mkdir(oldChat, 0o700), os.Chtimes(dir, old, old), os.Chtimes(oldChat, old, old)); err != nil {
		t.Fatal(err)
	}
	stage, _, _, err = b.NewUploadStage("chat-2")
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	for _, gone := range []string{dir, oldChat} {
		if _, err := os.Stat(gone); !os.IsNotExist(err) {
			t.Fatalf("%s stayed: %v", gone, err)
		}
	}
}

// A stage that no upload took goes after stageMaxAge, also when no other
// upload comes.
func TestSweepRemovesOldStagesWithoutAnUpload(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	stage, dir, _, err := b.NewUploadStage("chat-1")
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	fresh, freshDir, _, err := b.NewUploadStage("chat-2")
	if err != nil {
		t.Fatal(err)
	}
	_ = fresh.Close()
	old := time.Now().Add(-2 * stageMaxAge)
	if err := errors.Join(os.Chtimes(dir, old, old), os.Chtimes(filepath.Dir(dir), old, old)); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { b.SweepUploadStages(ctx, 10*time.Millisecond); close(done) }()
	t.Cleanup(func() { cancel(); <-done })
	deadline := time.Now().Add(5 * time.Second)
	for {
		if _, err := os.Stat(filepath.Dir(dir)); os.IsNotExist(err) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("old stage %s stayed", dir)
		}
		time.Sleep(10 * time.Millisecond)
	}
	if _, err := os.Stat(freshDir); err != nil {
		t.Fatalf("new stage removed: %v", err)
	}
}

// The waiting stages share the runtime tmpfs: a new stage gets only the room
// that they leave, and none when they fill it. Old stages give their room
// back.
func TestUploadRoomCountsTheWaitingStages(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	room, release := b.UploadRoom()
	release()
	if room.Bytes != UploadMaxBytes {
		t.Fatalf("room %d with no stage, want %d", room.Bytes, UploadMaxBytes)
	}
	stage, dir, _, err := b.NewUploadStage("chat-1")
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	fill := func(size int64) {
		t.Helper()
		f, err := os.Create(filepath.Join(dir, "f"))
		if err == nil {
			err = errors.Join(f.Truncate(size), f.Close())
		}
		if err != nil {
			t.Fatal(err)
		}
	}
	fill(UploadsMaxBytes - 10)
	if room, release = b.UploadRoom(); room.Bytes != 10 {
		t.Fatalf("room %d, want 10", room.Bytes)
	}
	release()
	fill(UploadsMaxBytes + 10)
	if room, release = b.UploadRoom(); room.Bytes != 0 {
		t.Fatalf("room %d with full stages, want 0", room.Bytes)
	}
	release()
	old := time.Now().Add(-2 * stageMaxAge)
	if err := os.Chtimes(dir, old, old); err != nil {
		t.Fatal(err)
	}
	if room, release = b.UploadRoom(); room.Bytes != UploadMaxBytes {
		t.Fatalf("room %d after the old stage went, want %d", room.Bytes, UploadMaxBytes)
	}
	release()
}

// Empty files use no bytes, but each waiting entry uses entry room, so
// batches of empty files cannot fill the runtime tmpfs with entries.
func TestUploadRoomCountsTheWaitingEntries(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	room, release := b.UploadRoom()
	release()
	if room.Entries != UploadsMaxEntries {
		t.Fatalf("entry room %d with no stage, want %d", room.Entries, UploadsMaxEntries)
	}
	stage, dir, _, err := b.NewUploadStage("chat-1")
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	for i := range UploadsMaxEntries {
		if err := os.WriteFile(filepath.Join(dir, fmt.Sprint(i)), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	room, release = b.UploadRoom()
	release()
	if room.Entries != 0 || room.Bytes != UploadMaxBytes {
		t.Fatalf("room %+v with only empty files waiting, want no entry room and all bytes", room)
	}
}
