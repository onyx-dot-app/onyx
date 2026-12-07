package cmd

import (
	"encoding/json"
	"fmt"
	"os/exec"
	"sort"
	"time"

	log "github.com/sirupsen/logrus"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/config"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/prompt"
)

const (
	onyxRepo               = "onyx-dot-app/onyx"
	deploymentWorkflowFile = "deployment.yml"

	runDiscoveryInterval = 5 * time.Second
	runDiscoveryTimeout  = 2 * time.Minute
	runProgressInterval  = 30 * time.Second

	buildPollTimeout = 120 * time.Minute
)

type runPolling struct {
	discoveryInterval time.Duration
	discoveryTimeout  time.Duration
	progressInterval  time.Duration
	bumpPRInterval    time.Duration
	bumpPRTimeout     time.Duration
}

func defaultRunPolling() runPolling {
	return runPolling{
		discoveryInterval: runDiscoveryInterval,
		discoveryTimeout:  runDiscoveryTimeout,
		progressInterval:  runProgressInterval,
		bumpPRInterval:    bumpPRPollInterval,
		bumpPRTimeout:     bumpPRDiscoveryTimeout,
	}
}

func resolveDeployTarget(flagRepo, flagWorkflow string, workflowSelector func(*config.Config) *string) (string, string, error) {
	cfg, err := config.Load()
	if err != nil {
		return "", "", fatalErrorf("Failed to load ods config: %w", err)
	}
	repoPtr := &cfg.Deploy.TargetRepo
	workflowPtr := workflowSelector(cfg)

	repo := flagRepo
	if repo == "" {
		repo = *repoPtr
	}
	workflow := flagWorkflow
	if workflow == "" {
		workflow = *workflowPtr
	}

	prompted := false
	if repo == "" {
		log.Infof("First-time setup: ods will save your deploy target to %s", paths.ConfigFilePath())
		repo = prompt.String("Deploy target repo (owner/name): ")
		prompted = true
	}
	if workflow == "" {
		workflow = prompt.String("Deploy workflow filename (e.g. some-workflow.yml): ")
		prompted = true
	}

	if prompted {
		*repoPtr = repo
		*workflowPtr = workflow
		if err := config.Save(cfg); err != nil {
			return "", "", fatalErrorf("Failed to save ods config: %w", err)
		}
		log.Infof("Saved deploy target to %s", paths.ConfigFilePath())
	}

	return repo, workflow, nil
}

func announceDeploymentRun(polling runPolling, tag string) {
	log.Info("Looking up the deployment run...")
	run, err := waitForNewRun(polling, onyxRepo, deploymentWorkflowFile, "push", tag, 0)
	if err != nil {
		log.Warnf("Could not find the deployment run for %s: %v", tag, err)
		log.Warnf("Find it at https://github.com/%s/actions/workflows/%s", onyxRepo, deploymentWorkflowFile)
		return
	}
	log.Infof("Deployment run: %s", run.URL)
	fmt.Println(run.URL)
}

type workflowRun struct {
	DatabaseID int64  `json:"databaseId"`
	Status     string `json:"status"`
	Conclusion string `json:"conclusion"`
	URL        string `json:"url"`
	Event      string `json:"event"`
	HeadBranch string `json:"headBranch"`
	HeadSHA    string `json:"headSha"`
}

const workflowRunJSONFields = "databaseId,status,conclusion,url,event,headBranch,headSha"

func latestWorkflowRunID(repo, workflowFile, event, branch string) (int64, error) {
	runs, err := listWorkflowRuns(repo, workflowFile, event, branch, 10)
	if err != nil {
		return 0, err
	}
	var maxID int64
	for _, r := range runs {
		if r.DatabaseID > maxID {
			maxID = r.DatabaseID
		}
	}
	return maxID, nil
}

func listWorkflowRuns(repo, workflowFile, event, branch string, limit int) ([]workflowRun, error) {
	args := []string{
		"run", "list",
		"-R", repo,
		"--workflow", workflowFile,
		"--limit", fmt.Sprintf("%d", limit),
		"--json", workflowRunJSONFields,
	}
	if event != "" {
		args = append(args, "--event", event)
	}
	if branch != "" {
		args = append(args, "--branch", branch)
	}
	cmd := exec.Command("gh", args...)
	output, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return nil, fmt.Errorf("gh run list failed: %w: %s", err, string(exitErr.Stderr))
		}
		return nil, fmt.Errorf("gh run list failed: %w", err)
	}
	var runs []workflowRun
	if err := json.Unmarshal(output, &runs); err != nil {
		return nil, fmt.Errorf("failed to parse gh run list output: %w", err)
	}
	sort.Slice(runs, func(i, j int) bool { return runs[i].DatabaseID > runs[j].DatabaseID })
	return runs, nil
}

func waitForNewRun(polling runPolling, repo, workflowFile, event, branch string, priorRunID int64) (*workflowRun, error) {
	return waitForRun(polling, repo, workflowFile, event, branch, func(r workflowRun) bool {
		return r.DatabaseID > priorRunID
	})
}

func waitForRunAtCommit(polling runPolling, repo, workflowFile, event, branch, sha string, priorRunID int64) (*workflowRun, error) {
	return waitForRun(polling, repo, workflowFile, event, branch, func(r workflowRun) bool {
		return r.DatabaseID > priorRunID && r.HeadSHA == sha
	})
}

func waitForRun(polling runPolling, repo, workflowFile, event, branch string, match func(workflowRun) bool) (*workflowRun, error) {
	deadline := time.Now().Add(polling.discoveryTimeout)
	for {
		runs, err := listWorkflowRuns(repo, workflowFile, event, branch, 5)
		if err != nil {
			return nil, err
		}
		for _, r := range runs {
			if match(r) {
				return &r, nil
			}
		}
		if time.Now().After(deadline) {
			return nil, fmt.Errorf("no matching run appeared within %s", polling.discoveryTimeout)
		}
		time.Sleep(polling.discoveryInterval)
	}
}

func waitForRunCompletion(polling runPolling, repo string, runID int64, timeout time.Duration, label string) error {
	deadline := time.Now().Add(timeout)
	for {
		run, err := getRun(repo, runID)
		if err != nil {
			return err
		}
		log.Infof("[%s] run %d status=%s conclusion=%s", label, runID, run.Status, run.Conclusion)
		if run.Status == "completed" {
			if run.Conclusion == "success" {
				return nil
			}
			return fmt.Errorf("%s run %d concluded with status %q (see %s)", label, runID, run.Conclusion, run.URL)
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("%s run %d did not complete within %s (see %s)", label, runID, timeout, run.URL)
		}
		time.Sleep(polling.progressInterval)
	}
}

func getRun(repo string, runID int64) (*workflowRun, error) {
	cmd := exec.Command(
		"gh", "run", "view", fmt.Sprintf("%d", runID),
		"-R", repo,
		"--json", workflowRunJSONFields,
	)
	output, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return nil, fmt.Errorf("gh run view failed: %w: %s", err, string(exitErr.Stderr))
		}
		return nil, fmt.Errorf("gh run view failed: %w", err)
	}
	var run workflowRun
	if err := json.Unmarshal(output, &run); err != nil {
		return nil, fmt.Errorf("failed to parse gh run view output: %w", err)
	}
	return &run, nil
}

func dispatchWorkflow(repo, workflowFile string, inputs map[string]string) error {
	args := []string{"workflow", "run", workflowFile, "-R", repo}
	for k, v := range inputs {
		args = append(args, "-f", fmt.Sprintf("%s=%s", k, v))
	}
	cmd := exec.Command("gh", args...)
	output, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("gh workflow run failed: %w: %s", err, string(output))
	}
	return nil
}
