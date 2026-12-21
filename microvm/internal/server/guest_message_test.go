package server

import (
	"testing"

	"google.golang.org/genproto/googleapis/rpc/errdetails"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"github.com/onyx-dot-app/onyx/microvm/internal/guestd"
)

func TestGuestErrNamesTheGuestReasonOnce(t *testing.T) {
	st, err := status.New(codes.FailedPrecondition, "the device is another image").
		WithDetails(&errdetails.ErrorInfo{Reason: "MANAGED_DEVICE_MISMATCH", Domain: guestd.ErrorDomain})
	if err != nil {
		t.Fatal(err)
	}
	got := guestErr(st.Err()).Error()
	want := "MANAGED_MOUNT_FAILED: guest daemon: MANAGED_DEVICE_MISMATCH: the device is another image"
	if got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
	if got := guestMessage(status.Error(codes.Unavailable, "no route")); got != "no route" {
		t.Fatalf("an error with no reason: got %q", got)
	}
}
