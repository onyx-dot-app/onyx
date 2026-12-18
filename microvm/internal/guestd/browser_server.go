package guestd

import (
	"context"
	"path/filepath"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd/browser"
	pb "github.com/onyx-dot-app/onyx/microvm/proto/sandboxd/v1"
)

var errNoBrowser = status.Error(codes.Unimplemented, "this daemon has no browser")

// BrowserStart implements pb.SandboxdServer. The service and Chrome get the
// env that a command with no env of its own gets, with the browser user's
// HOME, USER and LOGNAME. The profile is <session dir>/chrome. Before a
// launch the browser user gets the session directory and all in it. The
// chat session gets its directory and a downloads folder that the browser
// can write. service_protocol is set only when the relay listens.
func (s *Server) BrowserStart(ctx context.Context, req *pb.BrowserStartRequest) (*pb.BrowserStartResponse, error) {
	b := s.cfg.Browser
	if b == nil {
		return nil, errNoBrowser
	}
	id := req.GetProfileSessionId()
	dir, err := s.files.SessionDir(id)
	if err != nil {
		return nil, fileError(err)
	}
	var prepare func() error
	gid := -1
	if c := b.Credential(); c != nil {
		prepare = func() error { return s.files.OwnSession(id, int(c.Uid), int(c.Gid)) }
		gid = int(c.Gid)
	}
	if chat := req.GetChatSessionId(); chat != "" {
		if chat == id {
			return nil, apiError(pb.ErrorReason_INVALID_ARGUMENT, "chat_session_id is the profile session")
		}
		if err := s.files.BrowserDownloads(chat, gid); err != nil {
			return nil, fileError(err)
		}
	}
	if _, err := b.Start(ctx, filepath.Join(dir, "chrome"), s.commandEnv(nil), prepare); err != nil {
		return nil, apiError(pb.ErrorReason_BROWSER_START_FAILED, "%v", err)
	}
	resp := &pb.BrowserStartResponse{}
	if s.cfg.BrowserRelay {
		resp.ServiceProtocol = browser.ServiceProtocol
	}
	return resp, nil
}

// BrowserStop implements pb.SandboxdServer.
func (s *Server) BrowserStop(context.Context, *pb.BrowserStopRequest) (*pb.BrowserStopResponse, error) {
	b := s.cfg.Browser
	if b == nil {
		return nil, errNoBrowser
	}
	stopped, err := b.Stop()
	if err != nil {
		return nil, apiError(pb.ErrorReason_INTERNAL, "stop browser: %v", err)
	}
	return &pb.BrowserStopResponse{Stopped: stopped}, nil
}
