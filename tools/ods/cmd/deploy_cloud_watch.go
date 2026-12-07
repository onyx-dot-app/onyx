package cmd

import (
	"encoding/json"
	"fmt"
	"os/exec"
	"time"

	log "github.com/sirupsen/logrus"
)

const (
	cloudDeploymentRepoEnv = "ODS_CLOUD_DEPLOYMENT_REPO"
	bumpWorkflowFile       = "bump-cloud-version.yml"
	bumpPRBranchPrefix     = "bump-version/"

	dispatchJobName = "dispatch-cloud-deployment"

	bumpPRDiscoveryTimeout = 20 * time.Minute
	bumpPRPollInterval     = 15 * time.Second
)

func watchCloudRelease(polling runPolling, tag string) error {
	log.Info("Looking up the deployment run...")
	run, err := waitForNewRun(polling, onyxRepo, deploymentWorkflowFile, "push", tag, 0)
	if err != nil {
		return fmt.Errorf(
			"could not find the deployment run for %s (see https://github.com/%s/actions/workflows/%s): %w",
			tag, onyxRepo, deploymentWorkflowFile, err)
	}
	log.Infof("Deployment run: %s", run.URL)
	fmt.Println(run.URL)

	if buildErr := waitForRunCompletion(polling, onyxRepo, run.DatabaseID, buildPollTimeout, "build"); buildErr != nil {
		log.Warnf("Deployment run did not succeed: %v", buildErr)
		dispatched, err := dispatchJobSucceeded(run.DatabaseID)
		if err != nil {
			log.Warnf("Could not check the bump dispatch job: %v", err)
			return buildErr
		}
		if !dispatched {
			log.Warn("The bump dispatch has not succeeded, so a bump PR is not expected.")
			return buildErr
		}
		log.Info("The bump dispatch succeeded; waiting for the bump PR...")
		deployRepo, err := resolveInternalRepo(cloudDeploymentRepoEnv)
		if err != nil {
			log.Warnf("Could not resolve the internal infra repo: %v", err)
			return buildErr
		}
		pr, err := waitForBumpPR(polling, deployRepo, tag)
		if err != nil {
			log.Warnf("Bump PR lookup failed: %v", err)
			return buildErr
		}
		log.Warn("The deployment run did not succeed; review it before approving.")
		announceBumpPR(pr)
		return nil
	}

	log.Info("Build completed; waiting for the bump PR...")
	deployRepo, err := resolveInternalRepo(cloudDeploymentRepoEnv)
	if err != nil {
		return err
	}
	pr, err := waitForBumpPR(polling, deployRepo, tag)
	if err != nil {
		return fmt.Errorf("%w; check https://github.com/%s/actions/workflows/%s", err, deployRepo, bumpWorkflowFile)
	}
	announceBumpPR(pr)
	return nil
}

func announceBumpPR(pr *pullRequest) {
	switch pr.State {
	case "MERGED":
		log.Infof("Bump PR already merged: %s", pr.URL)
	case "CLOSED":
		log.Warnf("Bump PR was closed without merging: %s", pr.URL)
	default:
		log.Infof("Bump PR ready for approval: %s", pr.URL)
	}
	fmt.Println(pr.URL)
}

func waitForBumpPR(polling runPolling, deployRepo, tag string) (*pullRequest, error) {
	deadline := time.Now().Add(polling.bumpPRTimeout)
	for {
		pr, err := findBumpPR(deployRepo, tag)
		if err != nil {
			return nil, err
		}
		if pr != nil {
			return pr, nil
		}
		if time.Now().After(deadline) {
			return nil, fmt.Errorf("no bump PR for %s appeared within %s", tag, polling.bumpPRTimeout)
		}
		time.Sleep(polling.bumpPRInterval)
	}
}

func dispatchJobSucceeded(runID int64) (bool, error) {
	cmd := exec.Command(
		"gh", "run", "view", fmt.Sprintf("%d", runID),
		"-R", onyxRepo,
		"--json", "jobs",
	)
	output, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return false, fmt.Errorf("gh run view failed: %w: %s", err, string(exitErr.Stderr))
		}
		return false, fmt.Errorf("gh run view failed: %w", err)
	}
	var run struct {
		Jobs []struct {
			Name       string `json:"name"`
			Conclusion string `json:"conclusion"`
		} `json:"jobs"`
	}
	if err := json.Unmarshal(output, &run); err != nil {
		return false, fmt.Errorf("failed to parse gh run view output: %w", err)
	}
	for _, job := range run.Jobs {
		if job.Name == dispatchJobName {
			return job.Conclusion == "success", nil
		}
	}
	return false, nil
}

type pullRequest struct {
	Number int    `json:"number"`
	State  string `json:"state"`
	URL    string `json:"url"`
}

func findBumpPR(deployRepo, tag string) (*pullRequest, error) {
	cmd := exec.Command(
		"gh", "pr", "list",
		"-R", deployRepo,
		"--head", bumpPRBranchPrefix+tag,
		"--state", "all",
		"--json", "number,state,url",
	)
	output, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return nil, fmt.Errorf("gh pr list failed: %w: %s", err, string(exitErr.Stderr))
		}
		return nil, fmt.Errorf("gh pr list failed: %w", err)
	}
	var prs []pullRequest
	if err := json.Unmarshal(output, &prs); err != nil {
		return nil, fmt.Errorf("failed to parse gh pr list output: %w", err)
	}
	if len(prs) == 0 {
		return nil, nil
	}
	return &prs[0], nil
}
