package browser

import (
	"os"
	"path/filepath"
	"testing"
)

func openFDs(t *testing.T) int {
	t.Helper()
	ents, err := os.ReadDir("/proc/self/fd")
	if err != nil {
		t.Skip("no /proc/self/fd")
	}
	return len(ents)
}

// A stage that the caller keeps and removes later holds no directory handle
// in between.
func TestUploadStageKeepsNoHandle(t *testing.T) {
	b := New(Config{SocketDir: filepath.Join(shortDir(t), "sock")})
	before := openFDs(t)
	for range 5 {
		stage, dir, remove, err := b.NewUploadStage()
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
	stage, _, _, err := b.NewUploadStage()
	if err != nil {
		t.Fatal(err)
	}
	_ = stage.Close()
	if after := openFDs(t); after != before {
		t.Fatalf("open handles %d, want %d", after, before)
	}
}
