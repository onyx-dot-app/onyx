package cmd

import (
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
		Use:   "stamp <pr-number> [pr-number...]",
		Short: "Approve pull requests with your authenticated GitHub CLI account",
		Args:  cobra.MinimumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			return runStamp(cmd, repo, args, allowOSS, stack)
		},
	}
	cmd.Flags().StringVarP(&repo, "repo", "R", "onyx", "Repository name within onyx-dot-app")
	cmd.Flags().BoolVar(&allowOSS, "allow-oss", false, "Also approve PRs from external contributors")
	cmd.Flags().BoolVarP(&stack, "stack", "s", false, "Also approve every open PR stacked below and above each given PR")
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
			return nil, fmt.Errorf("invalid PR number %q", arg)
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

// stampStacks expands each PR to its stack: the chain of open PRs whose head
// branch is the next PR's base, then every open PR built on top. The default
// branch never joins a stack. PRs are ordered bottom to top.
func stampStacks(cmd *cobra.Command, repoName string, numbers []string) ([]string, error) {
	repo := exec.CommandContext(cmd.Context(), "gh", "repo", "view", "onyx-dot-app/"+repoName,
		"--json", "defaultBranchRef", "--jq", ".defaultBranchRef.name")
	repo.Stderr = cmd.ErrOrStderr()
	out, err := repo.Output()
	if err != nil {
		return nil, fmt.Errorf("find the default branch of onyx-dot-app/%s: %w", repoName, err)
	}
	defaultBranch := strings.TrimSpace(string(out))
	var stacked []string
	seen := map[int]bool{}
	for _, number := range numbers {
		prs, err := stampListPRs(cmd, repoName, "view", number)
		if err != nil {
			return nil, err
		}
		start := prs[0]
		below := []stampStackPR{}
		visited := map[int]bool{start.Number: true}
		for base := start.BaseRefName; base != defaultBranch; {
			parents, err := stampListPRs(cmd, repoName, "--head", base)
			if err != nil {
				return nil, err
			}
			if len(parents) != 1 || visited[parents[0].Number] {
				break
			}
			visited[parents[0].Number] = true
			below = append([]stampStackPR{parents[0]}, below...)
			base = parents[0].BaseRefName
		}
		stack := append(below, start)
		for i := len(below); i < len(stack); i++ {
			if stack[i].IsCrossRepository || stack[i].HeadRefName == defaultBranch {
				continue
			}
			children, err := stampListPRs(cmd, repoName, "--base", stack[i].HeadRefName)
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
		labels := make([]string, 0, len(stack))
		for _, pr := range stack {
			labels = append(labels, "#"+strconv.Itoa(pr.Number))
			if !seen[pr.Number] {
				seen[pr.Number] = true
				stacked = append(stacked, strconv.Itoa(pr.Number))
			}
		}
		if _, err := fmt.Fprintf(cmd.OutOrStdout(), "Stack for #%s: %s\n", number, strings.Join(labels, " -> ")); err != nil {
			return nil, err
		}
	}
	return stacked, nil
}

// stampListPRs runs "gh pr view <number>" or lists the open same-repository
// PRs that match a "--head" or "--base" branch.
func stampListPRs(cmd *cobra.Command, repoName, mode, value string) ([]stampStackPR, error) {
	repo := "onyx-dot-app/" + repoName
	fields := "number,baseRefName,headRefName,isCrossRepository"
	args := []string{"pr", "view", value, "--repo", repo, "--json", fields}
	if mode != "view" {
		args = []string{"pr", "list", "--repo", repo, "--state", "open", mode, value, "--limit", "100", "--json", fields}
	}
	list := exec.CommandContext(cmd.Context(), "gh", args...)
	list.Stderr = cmd.ErrOrStderr()
	out, err := list.Output()
	if err != nil {
		return nil, fmt.Errorf("find the stack of %s (%s %s): %w", repo, mode, value, err)
	}
	if mode == "view" {
		out = append(append([]byte("["), out...), ']')
	}
	var prs []stampStackPR
	if err := json.Unmarshal(out, &prs); err != nil {
		return nil, fmt.Errorf("read the stack of %s (%s %s): %w", repo, mode, value, err)
	}
	if mode == "view" && (len(prs) != 1 || prs[0].Number == 0) {
		return nil, fmt.Errorf("could not find %s#%s", repo, value)
	}
	if mode == "view" {
		return prs, nil
	}
	return slices.DeleteFunc(prs, func(pr stampStackPR) bool { return pr.IsCrossRepository }), nil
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
