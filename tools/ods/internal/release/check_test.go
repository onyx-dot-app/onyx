package release

import (
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/gittest"
)

func TestCheckTag_freshCloudTagPasses(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.0", repo.PostCutSHA)
	gittest.Git(t, repo.Work, "push", "--quiet", "origin", "v4.6.0-cloud.0")

	if err := CheckTag("v4.6.0-cloud.0"); err != nil {
		t.Errorf("expected the fresh tag to pass the check, got %v", err)
	}
}

func TestCheckTag_wrongCloudBaseErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-cloud.0", repo.PostCutSHA)

	err := CheckTag("v4.5.0-cloud.0")

	if err == nil || !strings.Contains(err.Error(), "expected base") || !strings.Contains(err.Error(), "v4.6.0") {
		t.Errorf("expected a wrong-base error naming v4.6.0, got %v", err)
	}
}

func TestCheckTag_skippedCounterErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.1", repo.PostCutSHA)

	err := CheckTag("v4.6.0-cloud.1")

	if err == nil || !strings.Contains(err.Error(), "out of sequence") || !strings.Contains(err.Error(), "v4.6.0-cloud.0") {
		t.Errorf("expected an out-of-sequence error naming v4.6.0-cloud.0, got %v", err)
	}
}

func TestCheckTag_supersededCounterErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.0", repo.PostCutSHA)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.1", repo.PostCutSHA)

	err := CheckTag("v4.6.0-cloud.0")

	if err == nil || !strings.Contains(err.Error(), "out of sequence") || !strings.Contains(err.Error(), "v4.6.0-cloud.2") {
		t.Errorf("expected an out-of-sequence error naming v4.6.0-cloud.2, got %v", err)
	}
}

func TestCheckTag_discoversCloudTagAtRef(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-cloud.0", repo.CutSHA)

	err := CheckTag(repo.CutSHA)

	if err != nil {
		t.Errorf("expected the discovered tag to pass the check, got %v", err)
	}
}

func TestCheckTag_nextStablePatchPasses(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.4.3", repo.PreCutSHA)

	if err := CheckTag("v4.4.3"); err != nil {
		t.Errorf("expected the next patch to pass the check, got %v", err)
	}
}

func TestCheckTag_firstStablePatchPasses(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0", repo.CutSHA)

	if err := CheckTag("v4.5.0"); err != nil {
		t.Errorf("expected the first patch to pass the check, got %v", err)
	}
}

func TestCheckTag_offBranchStableErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.4.3", repo.PostCutSHA)

	err := CheckTag("v4.4.3")

	if err == nil || !strings.Contains(err.Error(), "not on origin/release/v4.4") {
		t.Errorf("expected an off-branch error, got %v", err)
	}
}

func TestCheckTag_missingBranchErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v9.9.0", repo.PreCutSHA)

	err := CheckTag("v9.9.0")

	if err == nil || !strings.Contains(err.Error(), "release/v9.9") {
		t.Errorf("expected a missing-branch error, got %v", err)
	}
}

func TestCheckTag_stableOutOfSequenceErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	err := CheckTag("v4.4.2")
	if err == nil || !strings.Contains(err.Error(), "out of sequence") || !strings.Contains(err.Error(), "v4.4.0") {
		t.Errorf("expected an out-of-sequence error naming v4.4.0, got %v", err)
	}

	gittest.Git(t, repo.Work, "tag", "v4.4.4", repo.PreCutSHA)
	err = CheckTag("v4.4.4")
	if err == nil || !strings.Contains(err.Error(), "out of sequence") || !strings.Contains(err.Error(), "v4.4.3") {
		t.Errorf("expected an out-of-sequence error naming v4.4.3, got %v", err)
	}
}

func TestCheckTag_predecessorNotAncestorErrors(t *testing.T) {
	_, work := gittest.InitOriginAndWork(t)
	olderSHA := gittest.Commit(t, work, "a.txt")
	tipSHA := gittest.Commit(t, work, "b.txt")
	gittest.PublishMain(t, work)
	gittest.PublishReleaseBranch(t, work, "release/v1.0", tipSHA)
	gittest.Git(t, work, "tag", "v1.0.0", tipSHA)
	gittest.Git(t, work, "tag", "v1.0.1", olderSHA)
	t.Chdir(work)

	err := CheckTag("v1.0.1")

	if err == nil || !strings.Contains(err.Error(), "not an ancestor") {
		t.Errorf("expected a predecessor-not-ancestor error, got %v", err)
	}
}

func TestCheckTag_fetchFailureErrors(t *testing.T) {
	// Precondition: a tag that would pass the check, but an unreachable
	// origin. Unlike a cut, a check must not fall back to local tags: a stale
	// view could pass an out-of-sequence tag.
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.4.3", repo.PreCutSHA)
	gittest.Git(t, repo.Work, "remote", "set-url", "origin", t.TempDir())

	err := CheckTag("v4.4.3")

	if err == nil || !strings.Contains(err.Error(), "failed to fetch") {
		t.Errorf("expected a fetch failure error, got %v", err)
	}
}

func TestCheckTag_firstBetaPasses(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.0", repo.CutSHA)

	if err := CheckTag("v4.5.0-beta.0"); err != nil {
		t.Errorf("expected the first beta to pass the check, got %v", err)
	}
}

func TestCheckTag_nextBetaPasses(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.0", repo.CutSHA)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.1", repo.CutSHA)

	if err := CheckTag("v4.5.0-beta.1"); err != nil {
		t.Errorf("expected the next beta to pass the check, got %v", err)
	}
}

func TestCheckTag_offBranchBetaErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.0", repo.PostCutSHA)

	err := CheckTag("v4.5.0-beta.0")

	if err == nil || !strings.Contains(err.Error(), "not on origin/release/v4.5") {
		t.Errorf("expected an off-branch error, got %v", err)
	}
}

func TestCheckTag_skippedBetaCounterErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.1", repo.CutSHA)

	err := CheckTag("v4.5.0-beta.1")

	if err == nil || !strings.Contains(err.Error(), "out of sequence") || !strings.Contains(err.Error(), "v4.5.0-beta.0") {
		t.Errorf("expected an out-of-sequence error naming v4.5.0-beta.0, got %v", err)
	}
}

func TestCheckTag_betaAfterStableErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.4.2-beta.0", repo.PreCutSHA)

	err := CheckTag("v4.4.2-beta.0")

	if err == nil || !strings.Contains(err.Error(), "already been released") {
		t.Errorf("expected an already-released error, got %v", err)
	}
}

func TestCheckTag_betaPredecessorNotAncestorErrors(t *testing.T) {
	_, work := gittest.InitOriginAndWork(t)
	olderSHA := gittest.Commit(t, work, "a.txt")
	tipSHA := gittest.Commit(t, work, "b.txt")
	gittest.PublishMain(t, work)
	gittest.PublishReleaseBranch(t, work, "release/v1.0", tipSHA)
	gittest.Git(t, work, "tag", "v1.0.0-beta.0", tipSHA)
	gittest.Git(t, work, "tag", "v1.0.0-beta.1", olderSHA)
	t.Chdir(work)

	err := CheckTag("v1.0.0-beta.1")

	if err == nil || !strings.Contains(err.Error(), "not an ancestor") {
		t.Errorf("expected a predecessor-not-ancestor error, got %v", err)
	}
}

func TestCheckTag_bareBetaFormErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta", repo.CutSHA)

	err := CheckTag("v4.5.0-beta")

	// Postcondition: the bare form is not a release tag; new betas must carry
	// a counter.
	if err == nil || !strings.Contains(err.Error(), "no cloud") {
		t.Errorf("expected a no-release-tag error, got %v", err)
	}
}

func TestCheckTag_noReleaseTagAtRefErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	err := CheckTag(repo.CutSHA)

	if err == nil || !strings.Contains(err.Error(), "no cloud") {
		t.Errorf("expected a no-release-tag error, got %v", err)
	}
}

func TestCheckTag_ambiguousRefErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.0", repo.PostCutSHA)

	err := CheckTag(repo.PostCutSHA)

	if err == nil || !strings.Contains(err.Error(), "multiple release tags") {
		t.Errorf("expected a multiple-release-tags error, got %v", err)
	}
}

func TestCheckTag_cloudTagOffMainErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "checkout", "--quiet", "-b", "side", repo.PostCutSHA)
	sideSHA := gittest.Commit(t, repo.Work, "side.txt")
	gittest.Git(t, repo.Work, "checkout", "--quiet", "main")
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.0", sideSHA)

	err := CheckTag("v4.6.0-cloud.0")

	if err == nil || !strings.Contains(err.Error(), "not on origin/main") {
		t.Errorf("expected a not-on-main error, got %v", err)
	}
}

func TestCheckTag_cloudFetchFailureErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.6.0-cloud.0", repo.PostCutSHA)
	gittest.Git(t, repo.Work, "remote", "set-url", "origin", t.TempDir())

	err := CheckTag("v4.6.0-cloud.0")

	if err == nil || !strings.Contains(err.Error(), "failed to fetch origin/main") {
		t.Errorf("expected a fetch failure error, got %v", err)
	}
}

func TestCheckTag_betaFetchFailureErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "tag", "v4.5.0-beta.0", repo.CutSHA)
	gittest.Git(t, repo.Work, "remote", "set-url", "origin", t.TempDir())

	err := CheckTag("v4.5.0-beta.0")

	if err == nil || !strings.Contains(err.Error(), "failed to fetch v4.5.0* tags") {
		t.Errorf("expected a fetch failure error, got %v", err)
	}
}

func TestCheckTag_unparseableNumbersError(t *testing.T) {
	gittest.SetupReleaseBranchRepo(t)

	for _, c := range []struct{ tag, want string }{
		{"v4.4.99999999999999999999", "failed to parse the patch number"},
		{"v4.5.0-beta.99999999999999999999", "failed to parse the counter"},
	} {
		err := CheckTag(c.tag)

		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("expected %q for %s, got %v", c.want, c.tag, err)
		}
	}
}

func TestCheckTag_missingTagErrors(t *testing.T) {
	gittest.SetupReleaseBranchRepo(t)

	for _, tag := range []string{"v4.6.0-cloud.3", "v4.4.3", "v4.5.0-beta.2"} {
		err := CheckTag(tag)

		if err == nil || !strings.Contains(err.Error(), "failed to resolve") {
			t.Errorf("expected a resolve error for %s, got %v", tag, err)
		}
	}
}

func TestCheckTag_shallowCloneErrors(t *testing.T) {
	gittest.SetupShallowClone(t)

	err := CheckTag("v4.5.0")

	if err == nil || !strings.Contains(err.Error(), "shallow clone") {
		t.Errorf("expected shallow-clone error, got %v", err)
	}
}
