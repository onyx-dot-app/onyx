package cmd

import (
	"slices"
	"strings"
	"testing"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/config"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/gittest"
)

func deployCompactRunListPolls(calls []string) []string {
	var out []string
	for i, call := range calls {
		if i > 0 && call == calls[i-1] && strings.HasPrefix(call, "run list ") {
			continue
		}
		out = append(out, call)
	}
	return out
}

func TestDevBuildTagName(t *testing.T) {
	const sha = "c86bc0eb5969add716957c9ca48b6a164358cb63"
	cases := []struct {
		ref  string
		want string
	}{
		{ref: "user/python-agent-sdk", want: "dev-build-python-agent-sdk-c86bc0e"},
		{ref: "origin/user/feat", want: "dev-build-feat-c86bc0e"},
		{ref: "release", want: "dev-build-release-c86bc0e"},
		{ref: "user/Feat_X//v2", want: "dev-build-feat-x-v2-c86bc0e"},
		{ref: "user/" + strings.Repeat("a", 39) + "-b", want: "dev-build-" + strings.Repeat("a", 39) + "-c86bc0e"},
		{ref: "user/___", want: "dev-build-c86bc0e"},
		{ref: sha, want: "dev-build-c86bc0e"},
	}
	for _, c := range cases {
		t.Run(c.ref, func(t *testing.T) {
			got := devBuildTagName(c.ref, sha)
			if got != c.want {
				t.Fatalf("expected %q, got %q", c.want, got)
			}
			if err := validateDevBuildTag(got); err != nil {
				t.Fatalf("derived tag %q is invalid: %v", got, err)
			}
		})
	}
}

func TestValidateDevBuildTag(t *testing.T) {
	cases := []struct {
		tag     string
		wantErr string
	}{
		{tag: "dev-build-feature-1a2b3c4"},
		{tag: "dev-build-v1.2_x"},
		{tag: "feature-1a2b3c4", wantErr: "must start with dev-build-"},
		{tag: "dev-build-", wantErr: "must start with dev-build-"},
		{tag: "dev-build-cloud-fix", wantErr: "must not contain \"cloud\""},
		{tag: "dev-build-Cloud-fix", wantErr: "must not contain \"cloud\""},
		{tag: "dev-build-a/b", wantErr: "valid Docker tag"},
		{tag: "dev-build-a..b", wantErr: "valid git tag name"},
		{tag: "dev-build-demo-dev", wantErr: "must not end in \"-dev\""},
		{tag: "dev-build-demo-DEV", wantErr: "must not end in \"-dev\""},
		{tag: "dev-build-dev-tools"},
		{tag: "dev-build-foo.", wantErr: "valid git tag name"},
		{tag: "dev-build-foo.lock", wantErr: "valid git tag name"},
		{tag: "dev-build-" + strings.Repeat("a", 115), wantErr: "valid Docker tag"},
	}
	for _, c := range cases {
		t.Run(c.tag, func(t *testing.T) {
			err := validateDevBuildTag(c.tag)
			if c.wantErr == "" && err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if c.wantErr != "" && (err == nil || !strings.Contains(err.Error(), c.wantErr)) {
				t.Fatalf("expected error containing %q, got %v", c.wantErr, err)
			}
		})
	}
}

const edgeTestBranch = "user/feat-x"

type edgeBranchRepo struct {
	origin  string
	work    string
	sha     string
	tag     string
	mainSHA string
}

func setupEdgeBranchRepo(t *testing.T) edgeBranchRepo {
	t.Helper()
	origin, work := gittest.InitOriginAndWork(t)
	mainSHA := gittest.Commit(t, work, "a.txt")
	gittest.PublishMain(t, work)
	gittest.Git(t, work, "checkout", "--quiet", "-b", edgeTestBranch)
	sha := gittest.Commit(t, work, "b.txt")
	gittest.Git(t, work, "push", "--quiet", "origin", edgeTestBranch)
	t.Chdir(work)
	return edgeBranchRepo{origin: origin, work: work, sha: sha, tag: "dev-build-feat-x-" + sha[:7], mainSHA: mainSHA}
}

// TestDeployEdge walks the flow against a real origin and a fake gh. Each case
// lists how many of the full flow's gh calls must happen, so a failing step
// must stop every later step. Consecutive identical run list polls are
// collapsed before comparing. A case with main set builds main and deploys the
// edge tag; each other case builds edgeTestBranch.
func TestDeployEdge(t *testing.T) {
	buildSucceeded := deployRun(t, workflowRun{DatabaseID: 101, Status: "completed", Conclusion: "success"})
	deploySucceeded := deployRun(t, workflowRun{DatabaseID: 8, Status: "completed", Conclusion: "success"})
	failed := deployRun(t, workflowRun{Status: "completed", Conclusion: "failure"})

	cases := []struct {
		name         string
		opts         DeployEdgeOptions
		rejectPushes bool
		override     map[string][]deployGHReply
		// overrideRunLists replaces the run list replies; it gets the
		// default ones, which name the commit of the case.
		overrideRunLists func(defaults []deployGHReply) []deployGHReply
		wantErr          string
		wantCalls        int
		wantPush         bool
		wantTag          string
		main             bool
		// promoted puts the edge tag on origin at the main commit, as the
		// build's promote-edge job does.
		promoted bool
	}{
		{name: "builds and deploys a branch", wantCalls: 8, wantPush: true},
		{name: "no ref builds main and deploys edge", main: true, promoted: true, wantCalls: 8, wantPush: true},
		{name: "ref main builds main and deploys edge", opts: DeployEdgeOptions{Ref: "main"}, main: true, promoted: true, wantCalls: 8, wantPush: true},
		{name: "ref origin/main builds main and deploys edge", opts: DeployEdgeOptions{Ref: "origin/main"}, main: true, promoted: true, wantCalls: 8, wantPush: true},
		{name: "tag override on main still deploys edge", opts: DeployEdgeOptions{Ref: "main", Tag: "dev-build-custom"}, main: true, promoted: true, wantCalls: 8, wantPush: true, wantTag: "dev-build-custom"},
		{name: "main is not deployed when the build did not move edge", main: true, wantErr: "The build did not move edge", wantCalls: 4, wantPush: true},
		{name: "tag override", opts: DeployEdgeOptions{Tag: "dev-build-custom"}, wantCalls: 8, wantPush: true, wantTag: "dev-build-custom"},
		{name: "no-wait-deploy skips the deploy watch", opts: DeployEdgeOptions{NoWaitDeploy: true}, wantCalls: 7, wantPush: true},
		{name: "dry run pushes and dispatches nothing", opts: DeployEdgeOptions{DryRun: true}, wantCalls: 1},
		{name: "ref missing on origin", opts: DeployEdgeOptions{Ref: "user/unpushed"}, wantErr: "origin does not have user/unpushed", wantCalls: 1},
		{name: "invalid tag override", opts: DeployEdgeOptions{Tag: "my-tag"}, wantErr: "must start with dev-build-", wantCalls: 1},
		{name: "rejected push", rejectPushes: true, wantErr: "Failed to push tag", wantCalls: 2},
		{
			name:      "failed build is not deployed",
			override:  map[string][]deployGHReply{"run-view": {failed}},
			wantErr:   "Build did not complete successfully",
			wantCalls: 4,
			wantPush:  true,
		},
		{
			name:             "build run never appears",
			overrideRunLists: func(d []deployGHReply) []deployGHReply { return d[:1] },
			wantErr:          "Failed to find the build run",
			wantCalls:        3,
			wantPush:         true,
		},
		{
			name: "prior deploy lookup fails",
			overrideRunLists: func(d []deployGHReply) []deployGHReply {
				return []deployGHReply{d[0], d[1], deployGHFailure("HTTP 500")}
			},
			wantErr:   "Failed to query existing deploy runs",
			wantCalls: 5,
			wantPush:  true,
		},
		{
			name:      "deploy dispatch fails",
			override:  map[string][]deployGHReply{"workflow-run": {deployGHFailure("HTTP 403")}},
			wantErr:   "Failed to dispatch deploy workflow",
			wantCalls: 6,
			wantPush:  true,
		},
		{
			name:             "deploy run never appears",
			overrideRunLists: func(d []deployGHReply) []deployGHReply { return d[:3] },
			wantErr:          "Failed to find dispatched deploy run",
			wantCalls:        7,
			wantPush:         true,
		},
		{
			name:      "failed deploy",
			override:  map[string][]deployGHReply{"run-view": {buildSucceeded, failed}},
			wantErr:   "Deploy did not complete successfully",
			wantCalls: 8,
			wantPush:  true,
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			deployIsolateConfigAndAppData(t)
			deploySaveConfig(t, &config.Config{
				Deploy:     config.DeployConfig{TargetRepo: "org/deploys"},
				DeployEdge: config.DeployCommandConfig{TargetWorkflow: "edge.yml"},
			})
			repo := setupEdgeBranchRepo(t)
			if c.promoted {
				gittest.Git(t, repo.origin, "tag", edgeTagName, repo.mainSHA)
			}
			if c.rejectPushes {
				gittest.RejectPushes(t, repo.origin)
			}
			sha, tag, deployTag := repo.sha, repo.tag, repo.tag
			if c.main {
				sha, tag, deployTag = repo.mainSHA, "dev-build-main-"+repo.mainSHA[:7], edgeTagName
			}
			if c.wantTag != "" {
				tag = c.wantTag
				if !c.main {
					deployTag = c.wantTag
				}
			}
			runLists := []deployGHReply{
				deployRuns(t, workflowRun{DatabaseID: 100, HeadSHA: "0ld"}),
				deployRuns(t, workflowRun{DatabaseID: 100, HeadSHA: "0ld"}, workflowRun{DatabaseID: 101, HeadSHA: sha}),
				deployRuns(t, workflowRun{DatabaseID: 7}),
				deployRuns(t, workflowRun{DatabaseID: 8}, workflowRun{DatabaseID: 7}),
			}
			replies := map[string][]deployGHReply{
				"run-list":     runLists,
				"run-view":     {buildSucceeded, deploySucceeded},
				"workflow-run": {{}},
			}
			if c.overrideRunLists != nil {
				replies["run-list"] = c.overrideRunLists(runLists)
			}
			for key, list := range c.override {
				replies[key] = list
			}
			gh := deployNewFakeGH(t, replies)
			deployCaptureOutput(t)

			opts := c.opts
			if opts.Ref == "" && !c.main {
				opts.Ref = edgeTestBranch
			}
			opts.Yes = true
			err := deployEdge(&opts, deployFastPolling())

			if c.wantErr == "" && err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if c.wantErr != "" && (err == nil || !strings.Contains(err.Error(), c.wantErr)) {
				t.Fatalf("expected error containing %q, got %v", c.wantErr, err)
			}
			fullCalls := []string{
				"--version",
				"run list -R onyx-dot-app/onyx --workflow deployment.yml --limit 10 " + deployRunJSONFields + " --event push --branch " + tag,
				"run list -R onyx-dot-app/onyx --workflow deployment.yml --limit 5 " + deployRunJSONFields + " --event push --branch " + tag,
				"run view 101 -R onyx-dot-app/onyx " + deployRunJSONFields,
				"run list -R org/deploys --workflow edge.yml --limit 10 " + deployRunJSONFields + " --event workflow_dispatch",
				"workflow run edge.yml -R org/deploys -f version_tag=" + deployTag,
				"run list -R org/deploys --workflow edge.yml --limit 5 " + deployRunJSONFields + " --event workflow_dispatch",
				"run view 8 -R org/deploys " + deployRunJSONFields,
			}
			if calls, want := deployCompactRunListPolls(gh.calls()), fullCalls[:c.wantCalls]; !slices.Equal(calls, want) {
				t.Fatalf("expected gh calls %q, got %q", want, calls)
			}
			pushed := gittest.TagExists(repo.origin, tag)
			if pushed != c.wantPush {
				t.Fatalf("expected %s on origin: %v, got %v", tag, c.wantPush, pushed)
			}
			if pushed {
				if got := gittest.Git(t, repo.origin, "rev-parse", "refs/tags/"+tag+"^{commit}"); got != sha {
					t.Fatalf("expected %s at %s, got %s", tag, sha, got)
				}
			}
			if c.promoted {
				if got := gittest.Git(t, repo.origin, "rev-parse", "refs/tags/"+edgeTagName+"^{commit}"); got != repo.mainSHA {
					t.Fatalf("only the build moves the edge tag; it moved to %s", got)
				}
			} else if gittest.TagExists(repo.origin, edgeTagName) {
				t.Fatal("only the build moves the edge tag")
			}
			if local := gittest.Git(t, repo.work, "tag", "--list", tag); local != "" {
				t.Fatalf("a deploy must not create local tag %s", local)
			}
		})
	}
}

func TestDeployEdge_branchReusesATagAlreadyAtTheCommit(t *testing.T) {
	deployIsolateConfigAndAppData(t)
	repo := setupEdgeBranchRepo(t)
	gittest.Git(t, repo.work, "tag", repo.tag, repo.sha)
	gittest.Git(t, repo.work, "push", "--quiet", "origin", repo.tag)
	// The newest run of the tag built another commit, and the run for this
	// commit is not listed yet on the first poll.
	gh := deployNewFakeGH(t, map[string][]deployGHReply{
		"run-list": {
			deployRuns(t, workflowRun{DatabaseID: 101, HeadSHA: "0ld"}),
			deployRuns(t, workflowRun{DatabaseID: 102, HeadSHA: repo.sha}, workflowRun{DatabaseID: 101, HeadSHA: "0ld"}),
			deployRuns(t, workflowRun{DatabaseID: 7}),
			deployRuns(t, workflowRun{DatabaseID: 8}),
		},
		"run-view":     {deployRun(t, workflowRun{DatabaseID: 102, Status: "completed", Conclusion: "success"})},
		"workflow-run": {{}},
	})
	deployCaptureOutput(t)

	opts := &DeployEdgeOptions{Ref: edgeTestBranch, TargetRepo: "org/deploys", TargetWorkflow: "edge.yml", Yes: true, NoWaitDeploy: true}
	if err := deployEdge(opts, deployFastPolling()); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	want := "run view 102 -R onyx-dot-app/onyx " + deployRunJSONFields
	if calls := gh.calls(); !slices.Contains(calls, want) {
		t.Fatalf("expected the build run at the tag's commit (%q), got %q", want, calls)
	}
}

func TestDeployEdge_branchRejectsATagAtAnotherCommit(t *testing.T) {
	deployIsolateConfigAndAppData(t)
	repo := setupEdgeBranchRepo(t)
	gittest.Git(t, repo.work, "tag", repo.tag, "main")
	gittest.Git(t, repo.work, "push", "--quiet", "origin", repo.tag)
	deployNewFakeGH(t, map[string][]deployGHReply{})
	deployCaptureOutput(t)

	opts := &DeployEdgeOptions{Ref: edgeTestBranch, TargetRepo: "org/deploys", TargetWorkflow: "edge.yml", Yes: true}
	err := deployEdge(opts, deployFastPolling())
	if err == nil || !strings.Contains(err.Error(), "already exists on origin") {
		t.Fatalf("expected an existing-tag error, got %v", err)
	}
}
