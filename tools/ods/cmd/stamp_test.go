package cmd

import (
	"bytes"
	"fmt"
	"io"
	"slices"
	"strings"
	"testing"
)

func TestStampApprovesEligiblePRs(t *testing.T) {
	for _, tc := range []struct {
		repo  string
		flags []string
	}{
		{"onyx-dot-app/onyx", nil},
		{"onyx-dot-app/onyx-internal", []string{"-R", "onyx-internal"}},
	} {
		t.Run(tc.repo, func(t *testing.T) {
			calls := gitrelFakeGH(t, `
"api user "*) echo reviewer ;;
*" number=1 "*|*" number=5 "*) echo '{"state":"OPEN","reviewDecision":"REVIEW_REQUIRED"}' ;;
*" number=2 "*) echo '{"state":"OPEN","reviewDecision":"APPROVED"}' ;;
*" number=3 "*) echo '{"state":"CLOSED"}' ;;
*" number=4 "*) echo '{"state":"MERGED"}' ;;
*" number=6 "*) echo '{"state":"OPEN","headRefOid":"abc","reviews":{"nodes":[{"state":"APPROVED","commit":{"oid":"abc"}}]}}' ;;
*" number=7 "*) echo '{"state":"OPEN","headRefOid":"def","reviews":{"nodes":[{"state":"APPROVED","commit":{"oid":"abc"}}]}}' ;;`)
			cmd := NewStampCommand()
			var output bytes.Buffer
			cmd.SetOut(&output)
			cmd.SetArgs(append(slices.Clone(tc.flags), "--allow-oss", "1", "2", "3", "4", "01", "5", "6", "7"))
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			var lookedUp, approved []string
			for _, args := range calls() {
				switch args[1] {
				case "graphql":
					if !slices.Contains(args, "repo="+strings.TrimPrefix(tc.repo, "onyx-dot-app/")) || !slices.Contains(args, "login=reviewer") {
						t.Fatalf("incorrect lookup arguments: %q", args)
					}
					for _, arg := range args {
						if strings.HasPrefix(arg, "number=") {
							lookedUp = append(lookedUp, strings.TrimPrefix(arg, "number="))
						}
					}
				case "review":
					gitrelAssertArgs(t, args, []string{"pr", "review", args[2], "--repo", tc.repo, "--approve"})
					approved = append(approved, args[2])
				}
			}
			if !slices.Equal(lookedUp, []string{"1", "2", "3", "4", "5", "6", "7"}) || !slices.Equal(approved, []string{"1", "5", "7"}) {
				t.Fatalf("looked up %v and approved %v", lookedUp, approved)
			}
			if !strings.Contains(output.String(), "Skipping #2 (already approved)") {
				t.Fatalf("missing approval status: %s", &output)
			}
		})
	}
}

func TestStampStopsOnError(t *testing.T) {
	for _, tc := range []struct {
		name      string
		args      []string
		gh        string
		wantCalls int
	}{
		{"invalid number after valid number", []string{"1", "zero"}, "", 0},
		{"number exceeds GraphQL Int", []string{"1", "2147483648"}, "", 0},
		{"qualified repo", []string{"--repo", "other/repo", "1"}, "", 0},
		{"lookup failure", []string{"1", "2"}, `"api graphql "*) exit 1 ;;`, 2},
		{"invalid response", []string{"1", "2"}, `"api graphql "*) echo invalid ;;`, 2},
		{"approval rejected", []string{"1", "2"}, `"api graphql "*) echo '{"state":"OPEN"}' ;;
"pr review "*) exit 1 ;;`, 3},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := gitrelFakeGH(t, "\"api user \"*) echo reviewer ;;\n"+tc.gh)
			cmd := NewStampCommand()
			cmd.SetArgs(append([]string{"--allow-oss"}, tc.args...))
			cmd.SetOut(io.Discard)
			cmd.SetErr(io.Discard)
			if err := cmd.Execute(); err == nil {
				t.Fatal("expected a command error")
			}
			if got := calls(); len(got) != tc.wantCalls {
				t.Fatalf("unexpected gh calls: %q", got)
			}
		})
	}
}

func TestStampAuthorPolicy(t *testing.T) {
	for _, tc := range []struct {
		actor, login, association string
		allowOSS, approve         bool
	}{
		{"User", "teammate", "MEMBER", false, true},
		{"User", "owner", "OWNER", false, true},
		{"Bot", "devin-ai-integration", "CONTRIBUTOR", false, true},
		{"Bot", "dependabot", "NONE", false, true},
		{"Bot", "mintlify", "CONTRIBUTOR", false, true},
		{"Bot", "other-app", "CONTRIBUTOR", false, false},
		{"User", "dependabot", "CONTRIBUTOR", false, false},
		{"User", "outside", "COLLABORATOR", false, false},
		{"User", "outside", "CONTRIBUTOR", true, true},
		{"", "", "NONE", false, false},
	} {
		t.Run(tc.actor+"-"+tc.login+"-"+tc.association, func(t *testing.T) {
			calls := gitrelFakeGH(t, fmt.Sprintf(`
"api user "*) echo reviewer ;;
"api graphql "*) echo '{"state":"OPEN","authorAssociation":"%s","author":{"__typename":"%s","login":"%s"}}' ;;`, tc.association, tc.actor, tc.login))
			args := []string{"1"}
			if tc.allowOSS {
				args = append(args, "--allow-oss")
			}
			cmd := NewStampCommand()
			cmd.SetArgs(args)
			cmd.SetOut(io.Discard)
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			reviews := gitrelCallsWithPrefix(calls(), "pr", "review")
			if (len(reviews) > 0) != tc.approve {
				t.Fatalf("expected approval %v, got %v", tc.approve, reviews)
			}
		})
	}
}

func TestStampStackApprovesWholeStack(t *testing.T) {
	for _, tc := range []struct {
		start, summary string
		approved       []string
	}{
		{"3", "#1, #2, #3, #7, #4, #5, #6, #11", []string{"1", "2", "3", "7", "4", "5", "6", "11"}},
		{"8", "#8", []string{"8"}},
		{"10", "#10", []string{"10"}},
	} {
		t.Run(tc.start, func(t *testing.T) {
			calls := gitrelFakeGH(t, `
"api user "*) echo reviewer ;;
"repo view "*) echo main ;;
"pr view 3 "*) echo '{"number":3,"baseRefName":"b2","headRefName":"b3"}' ;;
"pr view 8 "*) echo '{"number":8,"baseRefName":"main","headRefName":"b3","isCrossRepository":true}' ;;
"pr view 10 "*) echo '{"number":10,"baseRefName":"release","headRefName":"main"}' ;;
*"--head b1 "*) echo '[{"number":1,"baseRefName":"main","headRefName":"b1"}]' ;;
*"--head b2 "*) echo '[{"number":12,"baseRefName":"main","headRefName":"b2","isCrossRepository":true},{"number":2,"baseRefName":"b1","headRefName":"b2"}]' ;;
*"--base b1 "*) echo '[{"number":2,"baseRefName":"b1","headRefName":"b2"},{"number":7,"baseRefName":"b1","headRefName":"b7"}]' ;;
*"--base b2 "*) echo '[{"number":3,"baseRefName":"b2","headRefName":"b3"}]' ;;
*"--base b3 "*) echo '[{"number":5,"baseRefName":"b3","headRefName":"b5"},{"number":4,"baseRefName":"b3","headRefName":"b4"}]' ;;
*"--base b4 "*) echo '[{"number":6,"baseRefName":"b4","headRefName":"b6"}]' ;;
*"--base b5 "*) echo '[{"number":11,"baseRefName":"b5","headRefName":"b5","isCrossRepository":true}]' ;;
*"--base main "*) echo '[{"number":1,"baseRefName":"main","headRefName":"b1"}]' ;;
"pr list "*) echo '[]' ;;
"api graphql "*) echo '{"state":"OPEN"}' ;;`)
			cmd := NewStampCommand()
			var output bytes.Buffer
			cmd.SetOut(&output)
			cmd.SetArgs([]string{"--allow-oss", "--stack", tc.start})
			if err := cmd.Execute(); err != nil {
				t.Fatal(err)
			}
			var approved []string
			for _, args := range gitrelCallsWithPrefix(calls(), "pr", "review") {
				approved = append(approved, args[2])
			}
			if !slices.Equal(approved, tc.approved) {
				t.Fatalf("approved %v", approved)
			}
			if !strings.Contains(output.String(), "Stack for #"+tc.start+": "+tc.summary+"\n") {
				t.Fatalf("missing stack summary: %s", &output)
			}
		})
	}
}

func TestStampStackStopsOnIncompleteStack(t *testing.T) {
	var manyChildren []string
	for n := 10; n <= 10+stampStackListLimit; n++ {
		manyChildren = append(manyChildren, fmt.Sprintf(`{"number":%d,"baseRefName":"b3","headRefName":"c%d"}`, n, n))
	}
	for _, tc := range []struct {
		name, gh, want string
	}{
		{"ambiguous parent", `*"--head b2 "*) echo '[{"number":1,"baseRefName":"main","headRefName":"b2"},{"number":2,"baseRefName":"main","headRefName":"b2"}]' ;;`, "2 open PRs use b2"},
		{"too many children", `*"--head b2 "*) echo '[]' ;;
*"--base b3 "*) echo '[` + strings.Join(manyChildren, ",") + `]' ;;`, "more than 100 open PRs"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := gitrelFakeGH(t, `
"repo view "*) echo main ;;
"pr view 3 "*) echo '{"number":3,"baseRefName":"b2","headRefName":"b3"}' ;;
`+tc.gh)
			cmd := NewStampCommand()
			cmd.SetArgs([]string{"--stack", "3"})
			cmd.SetOut(io.Discard)
			cmd.SetErr(io.Discard)
			if err := cmd.Execute(); err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("expected an error with %q, got %v", tc.want, err)
			}
			if reviews := gitrelCallsWithPrefix(calls(), "pr", "review"); len(reviews) > 0 {
				t.Fatalf("approved PRs despite the error: %v", reviews)
			}
		})
	}
}

func TestStampStackApprovesGitHubStack(t *testing.T) {
	calls := gitrelFakeGH(t, `
"api user "*) echo reviewer ;;
"repo view "*) echo main ;;
"api repos/onyx-dot-app/onyx/stacks/20") echo '{"number":20,"pull_requests":[{"number":12},{"number":13},{"number":14}]}' ;;
"api repos/onyx-dot-app/onyx/stacks/"*) echo '{"message":"Not Found"}'; exit 1 ;;
"pr view 14 "*) echo '{"number":14,"baseRefName":"b13","headRefName":"b14"}' ;;
*"--head b13 "*) echo '[{"number":13,"baseRefName":"main","headRefName":"b13"}]' ;;
"pr list "*) echo '[]' ;;
"api graphql "*) echo '{"state":"OPEN"}' ;;`)
	cmd := NewStampCommand()
	var output bytes.Buffer
	cmd.SetOut(&output)
	cmd.SetArgs([]string{"--allow-oss", "-s", "20", "14"})
	if err := cmd.Execute(); err != nil {
		t.Fatal(err)
	}
	var approved []string
	for _, args := range gitrelCallsWithPrefix(calls(), "pr", "review") {
		approved = append(approved, args[2])
	}
	if !slices.Equal(approved, []string{"12", "13", "14"}) {
		t.Fatalf("approved %v", approved)
	}
	for _, want := range []string{"Stack #20: #12, #13, #14\n", "Stack for #14: #13, #14\n"} {
		if !strings.Contains(output.String(), want) {
			t.Fatalf("missing %q: %s", want, &output)
		}
	}
}

func TestStampStackReportsStackLookupError(t *testing.T) {
	gitrelFakeGH(t, `
"repo view "*) echo main ;;
"api repos/onyx-dot-app/onyx/stacks/20") echo 'gh: Resource not accessible (HTTP 403)' >&2; exit 1 ;;
"pr view 20 "*) echo 'Could not resolve to a PullRequest' >&2; exit 1 ;;`)
	cmd := NewStampCommand()
	cmd.SetArgs([]string{"-s", "20"})
	cmd.SetOut(io.Discard)
	cmd.SetErr(io.Discard)
	err := cmd.Execute()
	if err == nil || !strings.Contains(err.Error(), "look up onyx-dot-app/onyx#20") || !strings.Contains(err.Error(), "as a GitHub stack: gh: Resource not accessible (HTTP 403)") {
		t.Fatalf("expected both lookup errors, got %v", err)
	}
}
