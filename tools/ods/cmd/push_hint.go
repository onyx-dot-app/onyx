package cmd

import (
	"github.com/onyx-dot-app/onyx/tools/ods/internal/git"
)

func pushWithHookHint(noVerify bool, push func() error) error {
	if noVerify {
		return push()
	}
	hint := "Push is slow because the pre-push hooks are running. Re-run with --no-verify to skip them."
	return git.HintAfter(git.PushHookHintDelay, hint, push)
}
