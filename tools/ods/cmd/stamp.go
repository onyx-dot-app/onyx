package cmd

import (
	"encoding/json"
	"fmt"
	"os/exec"
	"regexp"
	"strconv"
	"strings"

	"github.com/spf13/cobra"
)

var stampRepoName = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)

func NewStampCommand() *cobra.Command {
	var repo string
	var allowOSS bool
	cmd := &cobra.Command{
		Use:   "stamp <pr-number> [pr-number...]",
		Short: "Approve pull requests with your authenticated GitHub CLI account",
		Args:  cobra.MinimumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			return runStamp(cmd, repo, args, allowOSS)
		},
	}
	cmd.Flags().StringVarP(&repo, "repo", "R", "onyx", "Repository name within onyx-dot-app")
	cmd.Flags().BoolVar(&allowOSS, "allow-oss", false, "Also approve PRs from external contributors")
	return cmd
}

func runStamp(cmd *cobra.Command, repoName string, args []string, allowOSS bool) error {
	if !stampRepoName.MatchString(repoName) || repoName == "." || repoName == ".." {
		return fmt.Errorf("--repo expects a repository name within onyx-dot-app, such as onyx-internal")
	}
	numbers, err := stampPRNumbers(args)
	if err != nil {
		return err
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
