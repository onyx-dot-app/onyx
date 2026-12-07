package cmd

import (
	"fmt"

	log "github.com/sirupsen/logrus"
	"github.com/spf13/cobra"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/git"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/prompt"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/release"
)

// ReleaseBetaOptions holds options for the release beta command.
type ReleaseBetaOptions struct {
	Ref       string
	Version   string
	NewBranch bool
	DryRun    bool
	Yes       bool
	Verify    bool
}

// NewReleaseBetaCommand creates the `ods release beta` command.
func NewReleaseBetaCommand() *cobra.Command {
	opts := &ReleaseBetaOptions{}

	cmd := &cobra.Command{
		Use:   "beta",
		Short: "Cut a beta release tag (vX.Y.Z-beta.N) on a new or existing release branch",
		Long: `Cut a beta release tag (vX.Y.Z-beta.N) and push it to origin.

The command asks which branch to cut on:

  - The newest release/vX.Y branch on origin. The base version is one patch
    past the highest stable vX.Y.* tag, so the first beta of a fresh branch is
    vX.Y.0-beta.0 and a beta cut after a stable release previews the next
    patch. N is one past the highest existing counter for the same base,
    starting at 0.
  - A new release/vX.Y+1 branch, one minor past the newest one, created from
    origin/main and tagged vX.Y+1.0-beta.0. --new-branch picks this
    non-interactively.

By default the branch tip is tagged (origin/main for a new branch); --ref
tags an older commit on it. --version pins the base outright and targets its
release branch.

Pushing the tag triggers deployment.yml, which builds the beta images and
moves the "beta" Docker tags.

To validate an existing tag instead of cutting one, see "ods release --check".

Example usage:

    $ ods release beta
    $ ods release beta --new-branch
    $ ods release beta --dry-run
    $ ods release beta --ref 1a2b3c4d
    $ ods release beta --version 4.7.0`,
		Args:         cobra.NoArgs,
		SilenceUsage: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			tag, err := releaseBeta(opts)
			if err != nil || tag == "" {
				return err
			}
			announceDeploymentRun(defaultRunPolling(), tag)
			return nil
		},
	}

	cmd.Flags().StringVar(&opts.Ref, "ref", "", "Commit-ish to tag; must be on the target release branch (default: its tip)")
	cmd.Flags().StringVar(&opts.Version, "version", "", "Base version override (X.Y.Z, no leading v); skips branch and patch detection")
	cmd.Flags().BoolVar(&opts.NewBranch, "new-branch", false, "Cut the first beta on a new release branch one minor past the newest one, instead of asking")
	cmd.Flags().BoolVar(&opts.DryRun, "dry-run", false, "Compute and print the tag but don't tag or push")
	cmd.Flags().BoolVar(&opts.Yes, "yes", false, "Skip the confirmation prompt")
	cmd.Flags().BoolVar(&opts.Verify, "verify", false, "Run pre-push hooks when pushing the tag; they are skipped by default")

	return cmd
}

func releaseBeta(opts *ReleaseBetaOptions) (string, error) {
	if opts.Version != "" && !release.IsBareVersion(opts.Version) {
		return "", fmt.Errorf("--version must be X.Y.Z with no leading v, got %q", opts.Version)
	}
	if opts.NewBranch && opts.Version != "" {
		return "", fmt.Errorf("--new-branch derives the base from the new branch, so it cannot be combined with --version")
	}

	newBranch := opts.NewBranch
	if !newBranch && !opts.Yes && !opts.DryRun && opts.Version == "" {
		chosen, ok, err := chooseNewBranch()
		if err != nil {
			return "", err
		}
		if !ok {
			log.Info("Exiting...")
			return "", nil
		}
		newBranch = chosen
	}
	if newBranch {
		return releaseBetaOnNewBranch(opts)
	}

	log.Info("Fetching the release branch and its tags from origin...")
	tag, sha, err := release.ComputeBetaTag(opts.Ref, opts.Version)
	if err != nil {
		return "", err
	}

	if opts.DryRun {
		log.Warnf("[DRY RUN] Would tag %.10s as %s and push", sha, tag)
		fmt.Println(tag)
		return "", nil
	}

	if !opts.Yes {
		if !prompt.Confirm(fmt.Sprintf("Tag %.10s as %s and push to trigger the beta build? (Y/n): ", sha, tag)) {
			log.Info("Exiting...")
			return "", nil
		}
		if err := verifyBetaStateUnchanged(tag, sha, opts); err != nil {
			return "", err
		}
	}

	if err := git.RunCommand("tag", tag, sha); err != nil {
		return "", fmt.Errorf("failed to create tag %s: %w", tag, err)
	}
	if err := git.PushTag(tag, false, opts.Verify); err != nil {
		if delErr := git.RunCommand("tag", "-d", tag); delErr != nil {
			log.Warnf("Also failed to delete local tag %s; remove it before retrying: %v", tag, delErr)
		}
		return "", fmt.Errorf("failed to push tag %s: %w", tag, err)
	}
	log.Infof("Pushed %s; deployment.yml will build the beta images.", tag)
	return tag, nil
}

func chooseNewBranch() (newBranch, ok bool, err error) {
	version, err := release.NewestReleaseVersion()
	if err != nil {
		return false, false, fmt.Errorf("failed to detect the newest release branch (pass --version or --new-branch to override): %w", err)
	}
	options := []string{
		fmt.Sprintf("Create a new release/%s from origin/main and cut its first beta", version.NextMinor()),
		fmt.Sprintf("Increment the existing release/%s beta", version),
	}

	index, ok := prompt.Select("Which release branch should the beta be cut on?", options, 0)
	if !ok {
		return false, false, nil
	}
	log.Info(options[index])
	return index == 0, true, nil
}

func releaseBetaOnNewBranch(opts *ReleaseBetaOptions) (string, error) {
	log.Info("Fetching main, the release branches, and their tags from origin...")
	branch, tag, sha, err := release.ComputeNewBetaBranch(opts.Ref)
	if err != nil {
		return "", err
	}

	if opts.DryRun {
		log.Warnf("[DRY RUN] Would create %s at %.10s, tag it %s, and push both", branch, sha, tag)
		fmt.Println(tag)
		return "", nil
	}

	if !opts.Yes {
		if !prompt.Confirm(fmt.Sprintf("Create %s at %.10s and tag it %s to trigger the beta build? (Y/n): ", branch, sha, tag)) {
			log.Info("Exiting...")
			return "", nil
		}
		freshBranch, freshTag, freshSHA, err := release.ComputeNewBetaBranch(opts.Ref)
		if err != nil {
			return "", err
		}
		if freshBranch != branch || freshTag != tag || freshSHA != sha {
			return "", fmt.Errorf("origin changed while waiting for confirmation: the cut was %s at %.10s tagged %s but is now %s at %.10s tagged %s; re-run to continue", branch, sha, tag, freshBranch, freshSHA, freshTag)
		}
	}

	if err := git.PushNewBranch(sha, branch, opts.Verify); err != nil {
		return "", fmt.Errorf("failed to push branch %s: %w", branch, err)
	}
	log.Infof("Created origin/%s at %.10s.", branch, sha)

	if err := git.RunCommand("tag", tag, sha); err != nil {
		return "", fmt.Errorf("failed to create tag %s (origin/%s now exists; re-run without --new-branch): %w", tag, branch, err)
	}
	if err := git.PushTag(tag, false, opts.Verify); err != nil {
		if delErr := git.RunCommand("tag", "-d", tag); delErr != nil {
			log.Warnf("Also failed to delete local tag %s; remove it before retrying: %v", tag, delErr)
		}
		return "", fmt.Errorf("failed to push tag %s (origin/%s now exists; re-run without --new-branch): %w", tag, branch, err)
	}
	log.Infof("Pushed %s; deployment.yml will build the beta images.", tag)
	return tag, nil
}

func verifyBetaStateUnchanged(tag, sha string, opts *ReleaseBetaOptions) error {
	freshTag, freshSHA, err := release.ComputeBetaTag(opts.Ref, opts.Version)
	if err != nil {
		return err
	}
	if freshTag != tag || freshSHA != sha {
		return fmt.Errorf("origin changed while waiting for confirmation: the computed tag was %s at %.10s but is now %s at %.10s; re-run to continue", tag, sha, freshTag, freshSHA)
	}
	return nil
}
