package release

import (
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/gittest"
)

func TestComputeCloudTag_postCutCommitBumpsPastNewestBranch(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	tag, err := ComputeCloudTag(repo.PostCutSHA, "")

	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v4.6.0-cloud.0" {
		t.Errorf("expected v4.6.0-cloud.0, got %s", tag)
	}
}

func TestComputeCloudTag_betweenCutsBumpsPastOlderBranch(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	// Under test: the v4.5 cut point is on release/v4.5 but not release/v4.4,
	// so its code ships in v4.5.0 and the tag must sort below v4.5.0.
	tag, err := ComputeCloudTag(repo.CutSHA, "")

	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v4.5.0-cloud.0" {
		t.Errorf("expected v4.5.0-cloud.0, got %s", tag)
	}
}

func TestComputeCloudTag_commitOnAllBranchesErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	_, err := ComputeCloudTag(repo.PreCutSHA, "")

	if err == nil || !strings.Contains(err.Error(), "already contained in every release branch") {
		t.Errorf("expected already-contained error, got %v", err)
	}
	if err == nil || !strings.Contains(err.Error(), "--version") {
		t.Errorf("expected a --version hint, got %v", err)
	}
}

func TestComputeCloudTag_noReleaseBranchesErrors(t *testing.T) {
	_, work := gittest.InitOriginAndWork(t)
	sha := gittest.Commit(t, work, "a.txt")
	gittest.PublishMain(t, work)
	t.Chdir(work)

	_, err := ComputeCloudTag(sha, "")

	if err == nil || !strings.Contains(err.Error(), "no release/vX.Y branches") {
		t.Errorf("expected no-release-branches error, got %v", err)
	}
	if err == nil || !strings.Contains(err.Error(), "--version") {
		t.Errorf("expected a --version hint, got %v", err)
	}
}

func TestComputeCloudTag_skippedMinorStaysCutAnchored(t *testing.T) {
	betweenSHA, postSHA := gittest.SetupTwoBranchRepo(t, "release/v4.4", "release/v4.6")

	tag, err := ComputeCloudTag(betweenSHA, "")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v4.5.0-cloud.0" {
		t.Errorf("expected v4.5.0-cloud.0, got %s", tag)
	}
	tag, err = ComputeCloudTag(postSHA, "")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v4.7.0-cloud.0" {
		t.Errorf("expected v4.7.0-cloud.0, got %s", tag)
	}
}

func TestComputeCloudTag_doubleDigitMinorAndMajorBoundary(t *testing.T) {
	betweenSHA, postSHA := gittest.SetupTwoBranchRepo(t, "release/v4.10", "release/v5.0")

	tag, err := ComputeCloudTag(betweenSHA, "")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v4.11.0-cloud.0" {
		t.Errorf("expected v4.11.0-cloud.0, got %s", tag)
	}
	tag, err = ComputeCloudTag(postSHA, "")
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v5.1.0-cloud.0" {
		t.Errorf("expected v5.1.0-cloud.0, got %s", tag)
	}
}

func TestComputeCloudTag_commitNotOnMainErrors(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)
	gittest.Git(t, repo.Work, "checkout", "--quiet", "-b", "feature", repo.PreCutSHA)
	featureSHA := gittest.Commit(t, repo.Work, "f.txt")
	gittest.Git(t, repo.Work, "checkout", "--quiet", "main")

	_, err := ComputeCloudTag(featureSHA, "")

	if err == nil || !strings.Contains(err.Error(), "not on origin/main") {
		t.Errorf("expected not-on-main error, got %v", err)
	}
}

func TestComputeCloudTag_shallowCloneErrors(t *testing.T) {
	sha := gittest.SetupShallowClone(t)

	_, err := ComputeCloudTag(sha, "5.0.0")

	if err == nil || !strings.Contains(err.Error(), "shallow clone") {
		t.Errorf("expected shallow-clone error, got %v", err)
	}
}

func TestComputeCloudTag_versionOverride(t *testing.T) {
	repo := gittest.SetupReleaseBranchRepo(t)

	tag, err := ComputeCloudTag(repo.PostCutSHA, "5.0.0")

	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if tag != "v5.0.0-cloud.0" {
		t.Errorf("expected v5.0.0-cloud.0, got %s", tag)
	}
}

func TestNextSequencedTag_countersPerBase(t *testing.T) {
	_, work := gittest.InitOriginAndWork(t)
	sha := gittest.Commit(t, work, "a.txt")
	for _, tag := range []string{
		"v4.6.0-cloud.0", "v4.6.0-cloud.5",
		"v4.7.0-cloud.9", "v4.7.0-cloud.10",
		"v4.9.0-beta.1", "v4.9.0",
		"v4.10.0-cloud.5",
		"v4.12.0-cloud", "v4.12.0-cloud.abc", "v4.12.0-cloud.1.2", "v4.12.0-cloud.007",
	} {
		gittest.Git(t, work, "tag", tag, sha)
	}
	t.Chdir(work)

	cases := []struct {
		base string
		want string
	}{
		{"v4.6.0", "v4.6.0-cloud.6"},
		{"v4.7.0", "v4.7.0-cloud.11"},
		{"v4.8.0", "v4.8.0-cloud.0"},
		{"v4.9.0", "v4.9.0-cloud.0"},
		{"v4.10.0", "v4.10.0-cloud.6"},
		{"v4.12.0", "v4.12.0-cloud.0"},
		{"v4.1.0", "v4.1.0-cloud.0"},
	}
	for _, tc := range cases {
		t.Run(tc.base, func(t *testing.T) {
			tag, err := nextSequencedTag(tc.base+"-cloud.", "")
			if err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if tag != tc.want {
				t.Errorf("expected %s, got %s", tc.want, tag)
			}
		})
	}
}

func TestComputeCloudTag_unknownCommitErrors(t *testing.T) {
	gittest.SetupReleaseBranchRepo(t)

	_, err := ComputeCloudTag("0123456789abcdef0123456789abcdef01234567", "")

	if err == nil || !strings.Contains(err.Error(), "merge-base --is-ancestor") {
		t.Errorf("expected an ancestry error, got %v", err)
	}
}

func TestIsCloudTag(t *testing.T) {
	for _, c := range []struct {
		in   string
		want bool
	}{
		{"v4.7.0-cloud.3", true},
		{"v4.7.0-cloud.0", true},
		{"v4.7.0-cloud", false},
		{"v4.7.0-cloud.03", false},
		{"4.7.0-cloud.3", false},
		{"v4.7.0-beta.3", false},
	} {
		if got := IsCloudTag(c.in); got != c.want {
			t.Errorf("expected IsCloudTag(%q) = %v, got %v", c.in, c.want, got)
		}
	}
}
