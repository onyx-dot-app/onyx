package cmd

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os/exec"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"github.com/spf13/cobra"
)

var stampRepoName = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)

func NewStampCommand() *cobra.Command {
	var repo string
	var allowOSS, stack bool
	cmd := &cobra.Command{
		Use:   "stamp <number> [number...]",
		Short: "Approve pull requests with your authenticated GitHub CLI account",
		Args:  cobra.MinimumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			return runStamp(cmd, repo, args, allowOSS, stack)
		},
	}
	cmd.Flags().StringVarP(&repo, "repo", "R", "onyx", "Repository name within onyx-dot-app")
	cmd.Flags().BoolVar(&allowOSS, "allow-oss", false, "Also approve PRs from external contributors")
	cmd.Flags().BoolVarP(&stack, "stack", "s", false, "Approve each given GitHub stack, or every open PR stacked below and above each given PR")
	return cmd
}

func runStamp(cmd *cobra.Command, repoName string, args []string, allowOSS, stack bool) error {
	if !stampRepoName.MatchString(repoName) || repoName == "." || repoName == ".." {
		return fmt.Errorf("--repo expects a repository name within onyx-dot-app, such as onyx-internal")
	}
	numbers, err := stampPRNumbers(args)
	if err != nil {
		return err
	}
	if stack {
		if numbers, err = stampStacks(cmd, repoName, numbers); err != nil {
			return err
		}
	}
	user := exec.CommandContext(cmd.Context(), "gh", "api", "user", "--jq", ".login")
	user.Stderr = cmd.ErrOrStderr()
	out, err := user.Output()
	if err != nil {
		return fmt.Errorf("identify GitHub reviewer: %w", err)
	}
	login := strings.TrimSpace(string(out))
	if login == "" {
		return fmt.Errorf("GitHub returned an empty reviewer login")
	}
	for _, number := range numbers {
		if err := stampPR(cmd, repoName, number, login, allowOSS); err != nil {
			return err
		}
	}
	return nil
}

func stampPRNumbers(args []string) ([]string, error) {
	var numbers []string
	seen := make(map[int64]bool, len(args))
	for _, arg := range args {
		number, err := strconv.ParseInt(arg, 10, 32)
		if err != nil || number < 1 {
			return nil, fmt.Errorf("invalid PR or stack number %q", arg)
		}
		if seen[number] {
			continue
		}
		seen[number] = true
		numbers = append(numbers, strconv.FormatInt(number, 10))
	}
	return numbers, nil
}

type stampStackPR struct {
	Number                   int
	BaseRefName, HeadRefName string
	IsCrossRepository        bool
}

const (
	stampStackFields    = "number,baseRefName,headRefName,isCrossRepository"
	stampStackListLimit = 100
)

// stampStacks replaces each PR with its stack and drops repeats.
func stampStacks(cmd *cobra.Command, repoName string, numbers []string) ([]string, error) {
	defaultBranch, err := stampGH(cmd, "repo", "view", "onyx-dot-app/"+repoName, "--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name")
	if err != nil {
		return nil, fmt.Errorf("find the default branch of onyx-dot-app/%s: %w", repoName, err)
	}
	var stacked []string
	seen := map[int]bool{}
	for _, number := range numbers {
		label := "Stack for #" + number
		stack, stackErr := stampGitHubStack(cmd, repoName, number)
		if stackErr == nil {
			label = "Stack #" + number
		} else if stack, err = stampStack(cmd, repoName, strings.TrimSpace(string(defaultBranch)), number); err != nil {
			return nil, fmt.Errorf("%w (as a GitHub stack: %v)", err, stackErr)
		}
		labels := make([]string, 0, len(stack))
		for _, pr := range stack {
			labels = append(labels, "#"+strconv.Itoa(pr.Number))
			if !seen[pr.Number] {
				seen[pr.Number] = true
				stacked = append(stacked, strconv.Itoa(pr.Number))
			}
		}
		if _, err := fmt.Fprintf(cmd.OutOrStdout(), "%s: %s\n", label, strings.Join(labels, ", ")); err != nil {
			return nil, err
		}
	}
	return stacked, nil
}

// stampGitHubStack reads a GitHub stack. Stacks and PRs share one number
// space, so a lookup failure usually means the number is a PR.
func stampGitHubStack(cmd *cobra.Command, repoName, number string) ([]stampStackPR, error) {
	var stderr bytes.Buffer
	lookup := exec.CommandContext(cmd.Context(), "gh", "api", "repos/onyx-dot-app/"+repoName+"/stacks/"+number)
	lookup.Stderr = &stderr
	out, err := lookup.Output()
	if err != nil {
		if msg := strings.TrimSpace(stderr.String()); msg != "" {
			return nil, fmt.Errorf("%s", msg)
		}
		return nil, err
	}
	var stack struct {
		Number       int
		PullRequests []stampStackPR `json:"pull_requests"`
	}
	if err := json.Unmarshal(out, &stack); err != nil {
		return nil, fmt.Errorf("read stack: %w", err)
	}
	if strconv.Itoa(stack.Number) != number || len(stack.PullRequests) == 0 {
		return nil, fmt.Errorf("unexpected stack response")
	}
	return stack.PullRequests, nil
}

// stampStack follows base branches down to the default branch, then adds
// every open PR whose base is the head branch of a PR already in the stack.
func stampStack(cmd *cobra.Command, repoName, defaultBranch, number string) ([]stampStackPR, error) {
	repo := "onyx-dot-app/" + repoName
	out, err := stampGH(cmd, "pr", "view", number, "--repo", repo, "--json", stampStackFields)
	if err != nil {
		return nil, fmt.Errorf("look up %s#%s: %w", repo, number, err)
	}
	var start stampStackPR
	if err := json.Unmarshal(out, &start); err != nil {
		return nil, fmt.Errorf("read %s#%s: %w", repo, number, err)
	}
	stack := []stampStackPR{start}
	visited := map[int]bool{start.Number: true}
	for base := start.BaseRefName; base != defaultBranch; {
		// A fork branch with the same name is not a parent.
		parents, err := stampOpenPRs(cmd, repo, "--head", base)
		if err != nil {
			return nil, err
		}
		parents = slices.DeleteFunc(parents, func(pr stampStackPR) bool { return pr.IsCrossRepository })
		if len(parents) == 0 {
			break
		}
		if len(parents) > 1 {
			return nil, fmt.Errorf("cannot find the stack of %s#%s: %d open PRs use %s as their head branch", repo, number, len(parents), base)
		}
		if visited[parents[0].Number] {
			return nil, fmt.Errorf("cannot find the stack of %s#%s: its base branches form a cycle", repo, number)
		}
		visited[parents[0].Number] = true
		stack = append([]stampStackPR{parents[0]}, stack...)
		base = parents[0].BaseRefName
	}
	for i := 0; i < len(stack); i++ {
		// Fork heads and the default branch are not branches of this stack.
		if stack[i].IsCrossRepository || stack[i].HeadRefName == defaultBranch {
			continue
		}
		children, err := stampOpenPRs(cmd, repo, "--base", stack[i].HeadRefName)
		if err != nil {
			return nil, err
		}
		slices.SortFunc(children, func(a, b stampStackPR) int { return a.Number - b.Number })
		for _, child := range children {
			if !visited[child.Number] {
				visited[child.Number] = true
				stack = append(stack, child)
			}
		}
	}
	return stack, nil
}

func stampOpenPRs(cmd *cobra.Command, repo, filter, branch string) ([]stampStackPR, error) {
	out, err := stampGH(cmd, "pr", "list", "--repo", repo, "--state", "open", filter, branch,
		"--limit", strconv.Itoa(stampStackListLimit+1), "--json", stampStackFields)
	if err != nil {
		return nil, fmt.Errorf("list open PRs in %s with %s %s: %w", repo, filter, branch, err)
	}
	var prs []stampStackPR
	if err := json.Unmarshal(out, &prs); err != nil {
		return nil, fmt.Errorf("read open PRs in %s with %s %s: %w", repo, filter, branch, err)
	}
	if len(prs) > stampStackListLimit {
		return nil, fmt.Errorf("more than %d open PRs in %s use %s %s", stampStackListLimit, repo, filter, branch)
	}
	return prs, nil
}

func stampGH(cmd *cobra.Command, args ...string) ([]byte, error) {
	gh := exec.CommandContext(cmd.Context(), "gh", args...)
	gh.Stderr = cmd.ErrOrStderr()
	return gh.Output()
}

// Ignore comment-only reviews when finding the runner's most recent decision.
const stampPRQuery = `query($repo: String!, $number: Int!, $login: String!) {
	repository(owner: "onyx-dot-app", name: $repo) {
		pullRequest(number: $number) {
			state reviewDecision headRefOid
			authorAssociation author { __typename login }
			reviews(author: $login, last: 1, states: [APPROVED, CHANGES_REQUESTED, DISMISSED]) {
				nodes { state commit { oid } }
			}
		}
	}
}`

func stampPR(cmd *cobra.Command, repoName, number, login string, allowOSS bool) error {
	repo := "onyx-dot-app/" + repoName
	view := exec.CommandContext(cmd.Context(), "gh", "api", "graphql", "-f", "query="+stampPRQuery,
		"-f", "repo="+repoName, "-F", "number="+number, "-f", "login="+login, "--jq", ".data.repository.pullRequest")
	view.Stderr = cmd.ErrOrStderr()
	out, err := view.Output()
	if err != nil {
		return fmt.Errorf("look up %s#%s: %w", repo, number, err)
	}
	var pr struct {
		State, ReviewDecision, HeadRefOid, AuthorAssociation string
		Author                                               struct {
			Type  string `json:"__typename"`
			Login string
		}
		Reviews struct {
			Nodes []struct {
				State  string
				Commit struct{ Oid string }
			}
		}
	}
	if err := json.Unmarshal(out, &pr); err != nil {
		return fmt.Errorf("read %s#%s: %w", repo, number, err)
	}
	if pr.State == "" {
		return fmt.Errorf("could not find %s#%s", repo, number)
	}
	if pr.State != "OPEN" {
		_, err = fmt.Fprintf(cmd.OutOrStdout(), "Skipping #%s (%s).\n", number, strings.ToLower(pr.State))
		return err
	}
	if !allowOSS && !stampAuthorAllowed(pr.AuthorAssociation, pr.Author.Type, pr.Author.Login) {
		_, err = fmt.Fprintf(cmd.OutOrStdout(), "Skipping #%s (external author; use --allow-oss to include).\n", number)
		return err
	}
	if pr.ReviewDecision == "APPROVED" {
		_, err = fmt.Fprintf(cmd.OutOrStdout(), "Skipping #%s (already approved).\n", number)
		return err
	}
	for _, previous := range pr.Reviews.Nodes {
		if previous.State == "APPROVED" && previous.Commit.Oid == pr.HeadRefOid {
			_, err = fmt.Fprintf(cmd.OutOrStdout(), "Skipping #%s (you already approved this revision).\n", number)
			return err
		}
	}
	review := exec.CommandContext(cmd.Context(), "gh", "pr", "review", number, "--repo", repo, "--approve")
	review.Stdout = cmd.OutOrStdout()
	review.Stderr = cmd.ErrOrStderr()
	if err := review.Run(); err != nil {
		return fmt.Errorf("approve %s#%s: %w", repo, number, err)
	}
	_, err = fmt.Fprintf(cmd.OutOrStdout(), "Approved %s#%s.\n", repo, number)
	return err
}

func stampAuthorAllowed(association, actorType, login string) bool {
	switch actorType {
	case "User":
		return association == "MEMBER" || association == "OWNER"
	case "Bot":
		return login == "devin-ai-integration" || login == "dependabot" || login == "mintlify"
	default:
		return false
	}
}
