package guestd

import (
	"context"
	"os"
	"path/filepath"
	"syscall"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser"
	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/files"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

var errNoBrowser = status.Error(codes.Unimplemented, "this daemon has no browser")

// BrowserStart implements pb.SandboxdServer. The service and Chrome get the
// env that a command with no env of its own gets, with the browser user's
// HOME, USER and LOGNAME. The profile is <session dir>/chrome. Before a
// launch the browser user gets the session directory and all in it. The
// chat session gets its directory and a downloads folder that the browser
// can write. service_protocol is the one that the running service gives, set
// only when the relay listens.
func (s *Server) BrowserStart(ctx context.Context, req *pb.BrowserStartRequest) (*pb.BrowserStartResponse, error) {
	b := s.cfg.Browser
	if b == nil {
		return nil, errNoBrowser
	}
	id := req.GetProfileSessionId()
	dir, err := s.files.SessionPath(id)
	if err != nil {
		return nil, fileError(err)
	}
	prep := &browser.Prep{Run: func() error { _, err := s.files.SessionDir(id); return err }}
	c := b.Credential()
	if c != nil {
		prep = &browser.Prep{
			Check: func() error { return s.files.CheckSession(id) },
			Run:   func() error { return s.files.OwnSession(id, int(c.Uid), int(c.Gid)) },
		}
	}
	if chat := req.GetChatSessionId(); chat != "" {
		if chat == id {
			return nil, apiError(pb.ErrorReason_INVALID_ARGUMENT, "chat_session_id is the profile session")
		}
		if err := s.files.BrowserDownloads(chat, c); err != nil {
			return nil, fileError(err)
		}
	}
	if _, err := b.Start(ctx, filepath.Join(dir, "chrome"), s.commandEnv(nil), prep); err != nil {
		return nil, apiError(pb.ErrorReason_BROWSER_START_FAILED, "%v", err)
	}
	resp := &pb.BrowserStartResponse{}
	if s.cfg.BrowserRelay {
		p, err := b.ServiceProtocol(ctx)
		if err != nil {
			return nil, apiError(pb.ErrorReason_BROWSER_START_FAILED, "read the browser service protocol: %v", err)
		}
		resp.ServiceProtocol = p
	}
	return resp, nil
}

// BrowserStop implements pb.SandboxdServer.
func (s *Server) BrowserStop(_ context.Context, req *pb.BrowserStopRequest) (*pb.BrowserStopResponse, error) {
	b := s.cfg.Browser
	if b == nil {
		return nil, errNoBrowser
	}
	stop := b.Stop
	if req.GetDiscardProfile() {
		stop = b.Discard
	}
	stopped, err := stop()
	if err != nil {
		return nil, apiError(pb.ErrorReason_INTERNAL, "stop browser: %v", err)
	}
	return &pb.BrowserStopResponse{Stopped: stopped}, nil
}

// BrowserStageUpload implements pb.SandboxdServer.
func (s *Server) BrowserStageUpload(_ context.Context, req *pb.BrowserStageUploadRequest) (*pb.BrowserStageUploadResponse, error) {
	b := s.cfg.Browser
	if b == nil {
		return nil, errNoBrowser
	}
	chat := req.GetChatSessionId()
	dir, err := s.files.SessionPath(chat)
	if err != nil {
		return nil, fileError(err)
	}
	var owner *files.Owner
	if c := b.Credential(); c != nil {
		owner = &files.Owner{UID: int(c.Uid), GID: int(c.Gid)}
		// Only the profile session is private to the browser user: its
		// cookies must never go to a site.
		if fi, err := os.Lstat(dir); err == nil {
			if st, ok := fi.Sys().(*syscall.Stat_t); ok && st.Uid == c.Uid && fi.Mode().Perm()&0o077 == 0 {
				return nil, apiError(pb.ErrorReason_INVALID_ARGUMENT, "chat_session_id is the profile session")
			}
		}
	}
	if n := len(req.GetPaths()); n > browser.UploadMaxFiles {
		return nil, apiError(pb.ErrorReason_LIMIT_EXCEEDED, "an upload has at most %d files, got %d", browser.UploadMaxFiles, n)
	}
	room, release := b.UploadRoom()
	defer release()
	if room.Bytes == 0 {
		return nil, apiError(pb.ErrorReason_LIMIT_EXCEEDED,
			"the uploads that wait for the browser hold %d MiB; use them or wait up to 10 minutes", browser.UploadsMaxBytes>>20)
	}
	if room.Entries < browser.StageEntries(len(req.GetPaths())) {
		return nil, apiError(pb.ErrorReason_LIMIT_EXCEEDED,
			"too many uploaded files wait for the browser; use them or wait up to 10 minutes")
	}
	stage, stageDir, remove, err := b.NewUploadStage(chat)
	if err != nil {
		return nil, apiError(pb.ErrorReason_INTERNAL, "make the upload folder: %v", err)
	}
	defer func() { _ = stage.Close() }()
	// The daemon reads as the command user: the agent may upload only what
	// its commands can read.
	names, err := s.files.CopyOut(chat, req.GetPaths(), room.Bytes, stage, owner, s.cfg.CommandCredential)
	if err != nil {
		remove()
		return nil, fileError(err)
	}
	paths := make([]string, len(names))
	for i, n := range names {
		paths[i] = filepath.Join(stageDir, n)
	}
	return &pb.BrowserStageUploadResponse{Paths: paths}, nil
}

// WarmBrowser runs before the template health probe, with no session or user
// data. After Init, a restarted daemon instead saves a profile that an earlier
// process adopted and did not save.
func (s *Server) WarmBrowser(ctx context.Context) error {
	const dir = "/run/onyx-blank-browser"
	const profile = dir + "/chrome"
	b := s.cfg.Browser
	if b == nil {
		return errNoBrowser
	}
	c := b.Credential()
	if c == nil {
		return errNoBrowser
	}
	if s.state.Initialized {
		if err := b.RecoverAdopted(profile); err != nil {
			s.cfg.Log.Error("save the adopted template browser profile", "err", err)
		}
		return nil
	}
	if err := os.Mkdir(dir, 0700); err != nil {
		if !os.IsExist(err) {
			return err
		}
		// An earlier daemon process before Init left only a blank profile.
		if err := os.RemoveAll(dir); err != nil {
			return err
		}
		if err := os.Mkdir(dir, 0700); err != nil {
			return err
		}
	}
	if err := os.Chown(dir, int(c.Uid), int(c.Gid)); err != nil {
		return err
	}
	env := s.commandEnv(map[string]string{"XDG_CACHE_HOME": dir, "XDG_CONFIG_HOME": dir})
	if err := b.Warm(ctx, profile, env); err != nil {
		return err
	}
	protocol, err := b.ServiceProtocol(ctx)
	if err == nil && protocol != browser.ServiceProtocol {
		return status.Error(codes.FailedPrecondition, "incompatible template browser")
	}
	return err
}
