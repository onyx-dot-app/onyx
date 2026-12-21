package audit

import (
	"cmp"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	log "github.com/sirupsen/logrus"
)

// AlertLabel marks the tracking issue opened for each vulnerable package. The
// open issues are the alert state: one per branch exists while it is blocking.
const AlertLabel = "cve-alert"

// mainScope is the default scope and the only one whose issues need no
// branch in their title.
const mainScope = "main"

// scopeLabel names the branch an issue tracks, so a package's issues on main
// and on a release branch stay apart.
func scopeLabel(scope string) string { return AlertLabel + ":" + scope }

// AlertPendingLabel marks an issue whose alert has not been announced yet. The
// workflow removes it after the Slack post, and every sync until then
// announces the alert again, so a failed run never loses one.
const AlertPendingLabel = "cve-alert-pending"

// alertIssueLimit caps the open issues a sync reads. A sync that hits it fails,
// since the unread issues' packages would get duplicate issues.
const alertIssueLimit = 500

// alertMarker is the hidden line ending a tracking issue body that ties it to
// a package and records the advisory ids it has already alerted on. Keys can
// hold spaces ("GitHub Actions/..."), so the key match is lazy.
var alertMarker = regexp.MustCompile(`<!-- cve-alert:(.+?) ids=(\S*)(?: images=(\S+))? -->(?:\n<!-- cve-reports:(\S+) -->)?(?:\n<!-- cve-owners:(\S+) -->)?`)

// branchUnsafe matches runs of characters a fix branch name leaves out.
var branchUnsafe = regexp.MustCompile(`[^A-Za-z0-9._/-]+`)

// Advisory is one advisory affecting an alerted package.
type Advisory struct {
	ReleasePolicy bool     `json:"release_policy,omitempty"`
	ID            string   `json:"id"`
	Aliases       []string `json:"aliases,omitempty"`
	Severity      Severity `json:"severity"`
	Title         string   `json:"title,omitempty"`
	URL           string   `json:"url,omitempty"`
	FixedIn       string   `json:"fixed_in,omitempty"`
	// Images names the scanned images the advisory surfaced in. An advisory
	// found only in the lockfiles has none.
	Images []string `json:"images,omitempty"`
	// lendsNames marks a record from a non-blocking finding, kept only while
	// grouping to carry its names into a blocking advisory.
	lendsNames bool
	imageOnly  bool
}

// AlertReason says why a sync announces an alert.
type AlertReason string

const (
	AlertNew   AlertReason = "new"
	AlertGrown AlertReason = "grown"
	AlertRetry AlertReason = "retry"
)

// Alert groups the blocking findings for one package, the unit that gets a
// tracking issue, a fix PR, and a Slack post.
type Alert struct {
	// ImageFamilies are the base families to refresh for this package.
	ImageFamilies []string `json:"image_families,omitempty"`
	PinnedImages  []string `json:"pinned_images,omitempty"`
	ImageOnly     bool     `json:"image_only,omitempty"`
	// Older release workflows read pinned_images_only from the current scanner.
	PinnedImagesOnly bool       `json:"pinned_images_only,omitempty"`
	Key              string     `json:"key"`
	Ecosystem        string     `json:"ecosystem"`
	Package          string     `json:"package"`
	Advisories       []Advisory `json:"advisories"`
	Versions         []string   `json:"versions,omitempty"`
	Manifests        []string   `json:"manifests,omitempty"`
	// reports lists the sources needed to replace or close existing work.
	reports []string
	// Branch is where the workflow pushes the fix when Dependabot has no open
	// PR for the package, and whose PR a sync closes with the issue.
	Branch   string      `json:"branch"`
	Issue    int         `json:"issue,omitempty"`
	IssueURL string      `json:"issue_url,omitempty"`
	Reason   AlertReason `json:"reason,omitempty"`
}

// trackedIssue is an open tracking issue and the state it records.
type trackedIssue struct {
	Number  int
	URL     string
	Key     string
	IDs     []string
	Images  []string
	Reports []string
	Owners  []string
	Body    string
	Pending bool
}

type alertPlan struct {
	// Create holds alerts with no open issue, Update those with an advisory id
	// missing from their issue's marker, Retry those still pending
	// announcement. All three get announced.
	Create []Alert
	Update []Alert
	// Refresh records additional report coverage without announcing a known advisory.
	Refresh []trackedIssue
	// Known holds alerts with an open issue and nothing new to announce.
	Known []Alert
	Retry []Alert
	// Close holds issues whose package no longer blocks.
	Close []trackedIssue
}

// SyncAlertsOptions configures Sync.
type SyncAlertsOptions struct {
	// ResultFiles are JSON results written by `ods audit --format=json` or
	// `ods audit image --format=json`. Together they must cover every scan, or
	// the packages they omit have their issues closed.
	ResultFiles []string
	// IgnoreURL is the allowlist applied to the results. Unlike a scan, a sync
	// fails when it cannot fetch it, since every accepted advisory would
	// otherwise open an issue.
	IgnoreURL string
	// Scope is the branch the results came from, such as main or
	// release/v4.8, and defaults to main. Issues, labels, and fix branches
	// are keyed by it.
	Scope string
	// KeepOpen defers existing fixes and closures after a skipped scan.
	KeepOpen bool
	DryRun   bool
}

// SyncResult is what a sync found and recorded.
type SyncResult struct {
	// Announce holds the alerts to announce: new, grown, or still pending.
	Announce []Alert
	// Failing holds every alert with an unsuppressed blocking finding in this
	// run, announced or not, with its issue when it has one.
	Failing []Alert
}

// Sync keeps one open issue per package with an unsuppressed blocking
// finding. After a failed issue change it still returns the alerts it could
// record, with the error.
func Sync(opts SyncAlertsOptions) (SyncResult, error) {
	var blocking, scanned []Finding
	var packages []ScannedPackage
	reports := map[string]bool{}
	sources := map[string][]string{}
	for _, path := range opts.ResultFiles {
		res, err := readResult(path)
		if err != nil {
			return SyncResult{}, err
		}
		image := resultImage(path)
		// The report is the unit of coverage. Its findings can name different
		// images, such as the individual digests in the node-images report.
		report := image
		if filepath.Base(path) == "deps.json" {
			report = "deps"
		}
		if report != "" {
			reports[report] = true
		}
		for _, f := range res.Blocking {
			f.Image = cmp.Or(f.Image, image)
			sources[alertKey(f)] = appendUnique(sources[alertKey(f)], report)
			blocking = append(blocking, f)
		}
		scanned = append(scanned, res.Findings...)
		scanned = append(scanned, res.Ignored...)
		packages = append(packages, res.ScannedPackages...)
	}
	ignores, err := FetchIgnores(opts.IgnoreURL)
	if err != nil {
		return SyncResult{}, fmt.Errorf("failed to fetch the allowlist from %s: %w", opts.IgnoreURL, err)
	}
	scope := cmp.Or(opts.Scope, mainScope)
	alerts := groupAlerts(blocking, scanned, scope, ignores)

	open, err := listAlertIssues(scope)
	if err != nil {
		return SyncResult{}, err
	}
	for i := range alerts {
		alerts[i].reports = sources[alerts[i].Key]
	}
	covered := coveredEcosystems(scanned)
	for _, p := range packages {
		covered[alertKey(Finding{Ecosystem: p.Ecosystem, Package: p.Package})] = true
	}
	plan := planAlerts(alerts, open, scanCoverage{packages: covered, reports: reports, partial: opts.KeepOpen})

	if opts.DryRun {
		logPlan(plan)
		announce := slices.Concat(plan.Create, plan.Update, plan.Retry)
		return SyncResult{Announce: announce, Failing: failingAlerts(announce, plan)}, nil
	}
	announce, err := applyPlan(plan, scope)
	return SyncResult{Announce: announce, Failing: failingAlerts(announce, plan)}, err
}

// failingAlerts lists every planned alert once, preferring the announced copy,
// which carries the issue a create opened.
func failingAlerts(announced []Alert, plan alertPlan) []Alert {
	seen := map[string]bool{}
	var failing []Alert
	for _, a := range slices.Concat(announced, plan.Create, plan.Update, plan.Retry, plan.Known) {
		if !seen[a.Key] {
			seen[a.Key] = true
			failing = append(failing, a)
		}
	}
	sort.Slice(failing, func(i, j int) bool { return failing[i].Key < failing[j].Key })
	return failing
}

func resultImage(path string) string {
	image, ok := strings.CutPrefix(strings.TrimSuffix(filepath.Base(path), ".json"), "image-")
	if !ok {
		return ""
	}
	return image
}

// coveredEcosystems lists the ecosystems the scans reported any finding in.
// Only there does a package's absence mean it was fixed, not that a partial
// extraction missed it.
func coveredEcosystems(findings []Finding) map[string]bool {
	covered := map[string]bool{}
	for _, f := range findings {
		covered[canonicalEcosystem(f.Ecosystem)] = true
	}
	return covered
}

// applyPlan makes the issue changes and returns the alerts to announce whose
// issue it opened, updated, or found pending. It keeps going past a failed
// change, since each one retries on the next sync.
func applyPlan(plan alertPlan, scope string) ([]Alert, error) {
	var announced []Alert
	var errs []error
	creates := plan.Create
	if len(creates)+len(plan.Update) > 0 {
		if err := ensureAlertLabels(scope); err != nil {
			errs = append(errs, err)
			creates, plan.Update = nil, nil
		}
	}
	for _, a := range creates {
		if err := createAlertIssue(&a, scope); err != nil {
			errs = append(errs, err)
			continue
		}
		announced = append(announced, a)
	}
	for _, a := range plan.Update {
		// gh sends the label and the body as separate requests. Labelling first
		// means a failure can never leave the new advisory in the marker unmarked.
		if _, err := ghOutput("", "issue", "edit", strconv.Itoa(a.Issue), "--add-label", AlertPendingLabel); err != nil {
			errs = append(errs, fmt.Errorf("failed to mark issue #%d pending: %w", a.Issue, err))
			continue
		}
		if _, err := ghOutput(renderAlertBody(a), "issue", "edit", strconv.Itoa(a.Issue), "--body-file", "-"); err != nil {
			errs = append(errs, fmt.Errorf("failed to update issue #%d: %w", a.Issue, err))
			continue
		}
		log.Infof("Updated issue #%d for %s", a.Issue, a.Key)
		announced = append(announced, a)
	}
	for _, is := range plan.Refresh {
		if _, err := ghOutput(is.Body, "issue", "edit", strconv.Itoa(is.Number), "--body-file", "-"); err != nil {
			errs = append(errs, fmt.Errorf("failed to record scan reports on issue #%d: %w", is.Number, err))
		}
	}
	announced = append(announced, plan.Retry...)
	for _, is := range plan.Close {
		if err := closeAlert(is, scope); err != nil {
			errs = append(errs, err)
		}
	}
	return announced, errors.Join(errs...)
}

// closeAlert closes a resolved package's issue and the open PR on its fix
// branch. Dependabot's PR and a cherry-pick PR are left alone.
func closeAlert(is trackedIssue, scope string) error {
	comment := "This package no longer has a blocking finding: it was fixed or suppressed in the audit allowlist."
	out, err := ghOutput("", "pr", "list", "--state", "open", "--head", alertBranch(scope, is.Key), "--json", "number", "--jq", ".[].number")
	if err != nil {
		return fmt.Errorf("failed to find the fix PR for %s: %w", is.Key, err)
	}
	for pr := range strings.FieldsSeq(out) {
		if _, err := ghOutput("", "pr", "close", pr, "--comment", comment); err != nil {
			return fmt.Errorf("failed to close fix PR #%s for %s: %w", pr, is.Key, err)
		}
		log.Infof("Closed fix PR #%s for %s", pr, is.Key)
	}
	if _, err := ghOutput("", "issue", "close", strconv.Itoa(is.Number), "--comment", comment); err != nil {
		return fmt.Errorf("failed to close issue #%d: %w", is.Number, err)
	}
	log.Infof("Closed issue #%d for %s", is.Number, is.Key)
	return nil
}

// alertBranch names the fix branch for an alert key such as "npm/@scope/pkg"
// on a scope branch. The hash keeps keys that sanitize alike apart.
func alertBranch(scope, key string) string {
	sum := sha256.Sum256([]byte(key))
	safe := func(s string) string { return branchUnsafe.ReplaceAllString(strings.ReplaceAll(s, "@", ""), "-") }
	return "cve-alerts/" + safe(scope) + "/" + safe(key) + "-" + hex.EncodeToString(sum[:4])
}

func readResult(path string) (*Result, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var res Result
	if err := json.Unmarshal(data, &res); err != nil {
		return nil, fmt.Errorf("failed to parse audit result %s: %w", path, err)
	}
	return &res, nil
}

// groupAlerts folds blocking findings into one alert per package, merging an
// advisory's sources by id or alias. Scanned findings lend their names, so the
// allowlist also matches ids only a non-blocking source reported.
func groupAlerts(blocking, scanned []Finding, scope string, ignores []IgnoreEntry) []Alert {
	now := time.Now()
	byKey := map[string]*Alert{}
	var keys []string
	for _, f := range blocking {
		key := alertKey(f)
		a := byKey[key]
		if a == nil {
			eco := canonicalEcosystem(f.Ecosystem)
			a = &Alert{Key: key, Ecosystem: eco, Package: canonicalPackage(eco, f.Package), Branch: alertBranch(scope, key)}
			byKey[key] = a
			keys = append(keys, key)
		}
		if strings.Contains(f.Image, "@sha256:") {
			a.PinnedImages = appendUnique(a.PinnedImages, f.Image)
			name, _, _ := strings.Cut(f.Image, "@")
			name, _, _ = strings.Cut(filepath.Base(name), ":")
			a.ImageFamilies = appendUnique(a.ImageFamilies, name)
		} else if strings.Contains(f.Ecosystem, ":") {
			family := "python"
			if strings.Contains(f.Manifest, "node") {
				family = "node"
			}
			a.ImageFamilies = appendUnique(a.ImageFamilies, family)
		}
		a.Advisories = append(a.Advisories, Advisory{
			ID:            f.ID,
			Aliases:       slices.Clone(f.Aliases),
			Severity:      f.Severity,
			Title:         f.Title,
			URL:           f.URL,
			FixedIn:       f.FixedIn,
			ReleasePolicy: f.Source == nodeReleasePolicySource,
			Images:        appendUnique(nil, f.Image),
			imageOnly:     f.Image != "",
		})
		a.Versions = appendUnique(a.Versions, f.Version)
		a.Manifests = appendUnique(a.Manifests, f.Manifest)
	}
	for _, f := range scanned {
		if a := byKey[alertKey(f)]; a != nil {
			a.Advisories = append(a.Advisories, Advisory{ID: f.ID, Aliases: slices.Clone(f.Aliases), lendsNames: true})
		}
	}

	sort.Strings(keys)
	alerts := make([]Alert, 0, len(keys))
	for _, key := range keys {
		a := byKey[key]
		if a.Ecosystem == "Node.js" {
			// A single CVE can need different patches on each installed major.
			fixes := map[string][]string{}
			for _, adv := range a.Advisories {
				fixes[adv.ID] = appendUnique(fixes[adv.ID], adv.FixedIn)
			}
			for i, adv := range a.Advisories {
				versions := fixes[adv.ID]
				sort.Strings(versions)
				a.Advisories[i].FixedIn = strings.Join(versions, ", ")
			}
		}
		// Apply the allowlist after merging aliases and before choosing owners.
		a.Advisories = slices.DeleteFunc(mergeLinked(a.Advisories), func(adv Advisory) bool {
			return matchIgnore(Finding{ID: adv.ID, Aliases: adv.Aliases, Ecosystem: a.Ecosystem}, ignores, now) != nil
		})
		if len(a.Advisories) == 0 {
			continue
		}
		a.ImageOnly = !slices.ContainsFunc(a.Advisories, func(adv Advisory) bool { return !adv.imageOnly })
		a.PinnedImagesOnly = len(a.PinnedImages) > 0 && a.ImageOnly
		sort.Strings(a.Versions)
		sort.Strings(a.Manifests)
		sort.Strings(a.ImageFamilies)
		sort.Strings(a.PinnedImages)
		for i := range a.Advisories {
			sort.Strings(a.Advisories[i].Images)
		}
		sort.Slice(a.Advisories, func(i, j int) bool { return a.Advisories[i].ID < a.Advisories[j].ID })
		alerts = append(alerts, *a)
	}
	return alerts
}

func alertKey(f Finding) string {
	eco := canonicalEcosystem(f.Ecosystem)
	return eco + "/" + canonicalPackage(eco, f.Package)
}

// pythonNameSeparators matches the runs PEP 503 folds into one "-".
var pythonNameSeparators = regexp.MustCompile(`[-_.]+`)

func canonicalPackage(ecosystem, name string) string {
	if ecosystem != "PyPI" {
		return name
	}
	return pythonNameSeparators.ReplaceAllString(strings.ToLower(name), "-")
}

// mergeLinked joins advisories that share any id or alias, transitively, and
// drops the name-lending records no blocking advisory joined.
func mergeLinked(advs []Advisory) []Advisory {
	for i := 0; i < len(advs); i++ {
		for j := i + 1; j < len(advs); j++ {
			if !shareName(advs[i], advs[j]) {
				continue
			}
			advs[i] = unionAdvisory(advs[i], advs[j])
			advs = slices.Delete(advs, j, j+1)
			// advs[i] gained names, so rescan everything after it.
			j = i
		}
	}
	return slices.DeleteFunc(advs, func(adv Advisory) bool { return adv.lendsNames })
}

func advisoryNames(adv Advisory) []string {
	return append([]string{adv.ID}, adv.Aliases...)
}

func shareName(a, b Advisory) bool {
	return slices.ContainsFunc(advisoryNames(a), func(n string) bool {
		return slices.ContainsFunc(advisoryNames(b), func(m string) bool { return strings.EqualFold(n, m) })
	})
}

// unionAdvisory folds b into a. A blocking advisory keeps its id and fields
// over a name-lending one.
func unionAdvisory(a, b Advisory) Advisory {
	if a.lendsNames && !b.lendsNames {
		a, b = b, a
	}
	for _, n := range advisoryNames(b) {
		if !strings.EqualFold(n, a.ID) {
			a.Aliases = appendUnique(a.Aliases, n)
		}
	}
	a.Title = cmp.Or(a.Title, b.Title)
	a.URL = cmp.Or(a.URL, b.URL)
	a.FixedIn = cmp.Or(a.FixedIn, b.FixedIn)
	a.Images = appendUnique(a.Images, b.Images...)
	a.imageOnly = a.imageOnly && (b.lendsNames || b.imageOnly)
	return a
}

// Owners describe the work sent to triage. Report coverage can grow on a
// partial run without assigning that work to anyone.
func (a Alert) owners() []string {
	var owners []string
	if !a.ImageOnly {
		owners = append(owners, "app")
	}
	if slices.ContainsFunc(a.Advisories, func(adv Advisory) bool { return len(adv.Images) > 0 }) {
		owners = append(owners, "image")
	}
	return owners
}

type scanCoverage struct {
	packages map[string]bool
	reports  map[string]bool
	partial  bool
}

// A partial snapshot may add evidence, but cannot replace an existing
// issue or fix. The three final images supersede the legacy OS-only scan.
func (c scanCoverage) completeFor(is trackedIssue) bool {
	if c.partial {
		return false
	}
	for _, report := range is.Reports {
		if report == "sandbox" && c.reports["sandbox-runtime"] && c.reports["sandbox-container"] && c.reports["sandbox-rootfs"] {
			continue
		}
		if !c.reports[report] {
			return false
		}
	}
	return true
}

func planAlerts(alerts []Alert, open []trackedIssue, coverage scanCoverage) alertPlan {
	byKey := make(map[string]trackedIssue, len(open))
	for _, is := range open {
		byKey[is.Key] = is
	}

	var plan alertPlan
	seen := map[string]bool{}
	for _, a := range alerts {
		seen[a.Key] = true
		is, ok := byKey[a.Key]
		// An older workflow can rerun on this branch with fewer reports.
		// Preserve past evidence even if it updates the issue with new findings.
		a.reports = appendUnique(slices.Clone(is.Reports), a.reports...)
		sort.Strings(a.reports)
		if !ok {
			a.Reason = AlertNew
			plan.Create = append(plan.Create, a)
			continue
		}
		a.Issue, a.IssueURL = is.Number, is.URL
		complete := coverage.completeFor(is)
		switch {
		case !complete:
			plan.Known = append(plan.Known, a)
		case hasNewWork(a, is):
			a.Reason = AlertGrown
			plan.Update = append(plan.Update, a)
		case is.Pending:
			a.Reason = AlertRetry
			plan.Retry = append(plan.Retry, a)
		default:
			plan.Known = append(plan.Known, a)
		}
		baseline := complete && len(is.Owners) == 0 && len(a.reports) > 0
		if a.Reason != AlertGrown && (baseline || len(a.reports) > len(is.Reports)) {
			if baseline {
				is.Owners = a.owners()
			}
			// A partial scan must not replace the existing advisory list.
			is.Body = withReports(is.Body, a.reports, is.Owners)
			plan.Refresh = append(plan.Refresh, is)
		}
	}
	for _, is := range open {
		if seen[is.Key] {
			continue
		}
		if eco, _, _ := strings.Cut(is.Key, "/"); !coverage.packages[eco] && !coverage.packages[is.Key] {
			log.Warnf("Keeping issue #%d for %s open: no scan covered this package or reported a %s finding", is.Number, is.Key, eco)
			continue
		}
		if !coverage.completeFor(is) {
			continue
		}
		plan.Close = append(plan.Close, is)
	}
	return plan
}

// An advisory can already be known under an alias when another owner
// needs to act. A digest rotation alone does not add an owner.
func hasNewWork(a Alert, is trackedIssue) bool {
	// Older issues lack owner history. Recheck mixed work once.
	owners := a.owners()
	if len(is.Owners) == 0 && len(owners) > 1 && len(a.reports) > 0 {
		return true
	}
	if len(is.Owners) > 0 {
		for _, owner := range owners {
			if !slices.Contains(is.Owners, owner) {
				return true
			}
		}
	}
	for _, ref := range a.PinnedImages {
		image, _, _ := strings.Cut(ref, "@")
		if !slices.Contains(is.Images, image) {
			return true
		}
	}
	for _, adv := range a.Advisories {
		known := slices.ContainsFunc(advisoryNames(adv), func(name string) bool {
			return slices.ContainsFunc(is.IDs, func(id string) bool { return strings.EqualFold(id, name) })
		})
		if !known {
			return true
		}
	}
	return false
}

// markerIDs lists every id and alias of a's advisories for the issue marker.
func markerIDs(a Alert) string {
	var names []string
	for _, adv := range a.Advisories {
		names = appendUnique(names, advisoryNames(adv)...)
	}
	return strings.Join(names, ",")
}

func logPlan(plan alertPlan) {
	for _, a := range plan.Create {
		log.Infof("[dry run] would open an issue for %s (%s)", a.Key, advisoryIDs(a))
	}
	for _, a := range plan.Update {
		log.Infof("[dry run] would update issue #%d for %s (%s)", a.Issue, a.Key, advisoryIDs(a))
	}
	for _, is := range plan.Refresh {
		log.Infof("[dry run] would record scan reports on issue #%d for %s", is.Number, is.Key)
	}
	for _, a := range plan.Retry {
		log.Infof("[dry run] would announce pending issue #%d for %s again", a.Issue, a.Key)
	}
	for _, is := range plan.Close {
		log.Infof("[dry run] would close issue #%d for %s", is.Number, is.Key)
	}
}

func advisoryIDs(a Alert) string {
	ids := make([]string, 0, len(a.Advisories))
	for _, adv := range a.Advisories {
		ids = append(ids, adv.ID)
	}
	return strings.Join(ids, ",")
}

// renderAlertBody renders the tracking issue body, ending with the marker that
// ties the issue to its package.
func renderAlertBody(a Alert) string {
	var b strings.Builder
	if slices.ContainsFunc(a.Advisories, func(adv Advisory) bool { return adv.ReleasePolicy }) {
		fmt.Fprintf(&b, "`%s` (%s) has a blocking security release requirement.\n\n", a.Package, a.Ecosystem)
	} else {
		fmt.Fprintf(&b, "`%s` (%s) has a blocking vulnerability.\n\n", a.Package, a.Ecosystem)
	}
	b.WriteString("| Advisory | Severity | Fixed in | Summary |\n|---|---|---|---|\n")
	for _, adv := range a.Advisories {
		id := adv.ID
		if adv.URL != "" {
			id = fmt.Sprintf("[%s](%s)", adv.ID, adv.URL)
		}
		fmt.Fprintf(&b, "| %s | %s | %s | %s |\n", id, adv.Severity, orDash(adv.FixedIn), tableCell(adv.Title))
	}
	if len(a.Versions) > 0 {
		fmt.Fprintf(&b, "\n**Installed:** %s\n", strings.Join(a.Versions, ", "))
	}
	if len(a.PinnedImages) > 0 {
		b.WriteString("\n**Affected image pins:**\n")
		for _, ref := range a.PinnedImages {
			fmt.Fprintf(&b, "- `%s`\n", ref)
		}
	}
	if len(a.Manifests) > 0 {
		fmt.Fprintf(&b, "\n**Found in:**\n")
		for _, m := range a.Manifests {
			fmt.Fprintf(&b, "- `%s`\n", m)
		}
	}
	b.WriteString("\nThis issue closes by itself once the finding is fixed or suppressed in the audit allowlist.\n\n")
	fmt.Fprintf(&b, "<!-- cve-alert:%s ids=%s", a.Key, markerIDs(a))
	if len(a.PinnedImages) > 0 {
		var names []string
		for _, ref := range a.PinnedImages {
			name, _, _ := strings.Cut(ref, "@")
			names = appendUnique(names, name)
		}
		fmt.Fprintf(&b, " images=%s", strings.Join(names, ","))
	}
	b.WriteString(" -->\n")
	return withReports(b.String(), a.reports, a.owners())
}

// Keep the identity marker readable by the previous scanner. Only touch
// the last marker, the one parseTrackedIssue reads.
func withReports(body string, reports, owners []string) string {
	if len(reports) == 0 {
		return body
	}
	matches := alertMarker.FindAllStringIndex(body, -1)
	if len(matches) == 0 {
		return body
	}
	last := matches[len(matches)-1]
	start, end := last[0], last[1]
	identity, _, _ := strings.Cut(body[start:end], "\n")
	metadata := "\n<!-- cve-reports:" + strings.Join(reports, ",") + " -->"
	if len(owners) > 0 {
		metadata += "\n<!-- cve-owners:" + strings.Join(owners, ",") + " -->"
	}
	return body[:start] + identity + metadata + body[end:]
}

// tableCell fits advisory text into a table cell. Escaping "<" keeps the text
// from opening an HTML comment that could pose as the marker.
func tableCell(s string) string {
	return orDash(strings.NewReplacer("|", `\|`, "\n", " ", "<", "&lt;").Replace(s))
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}

// parseTrackedIssue reads the last marker from an issue body, the one the sync
// wrote. ok is false for an issue with the label but no marker, which a sync
// leaves alone.
func parseTrackedIssue(number int, url, body string, pending bool) (trackedIssue, bool) {
	all := alertMarker.FindAllStringSubmatch(body, -1)
	if len(all) == 0 {
		return trackedIssue{}, false
	}
	m := all[len(all)-1]
	is := trackedIssue{Number: number, URL: url, Key: m[1], Body: body, Pending: pending}
	if m[5] != "" {
		is.Owners = strings.Split(m[5], ",")
	}
	if m[4] != "" {
		is.Reports = strings.Split(m[4], ",")
	}
	if m[3] != "" {
		is.Images = strings.Split(m[3], ",")
	}
	if m[2] != "" {
		is.IDs = strings.Split(m[2], ",")
	}
	return is, true
}

func listAlertIssues(scope string) ([]trackedIssue, error) {
	out, err := ghOutput("", "issue", "list",
		"--label", AlertLabel,
		"--label", scopeLabel(scope),
		"--state", "open",
		"--limit", strconv.Itoa(alertIssueLimit),
		"--json", "number,url,body,labels",
	)
	if err != nil {
		return nil, fmt.Errorf("failed to list %s issues: %w", AlertLabel, err)
	}
	type ghLabel struct {
		Name string `json:"name"`
	}
	var raw []struct {
		Number int       `json:"number"`
		URL    string    `json:"url"`
		Body   string    `json:"body"`
		Labels []ghLabel `json:"labels"`
	}
	if err := json.Unmarshal([]byte(out), &raw); err != nil {
		return nil, fmt.Errorf("failed to parse %s issues: %w", AlertLabel, err)
	}
	if len(raw) >= alertIssueLimit {
		return nil, fmt.Errorf("found %d open %s issues, the most a sync reads; close stale ones first", len(raw), AlertLabel)
	}
	issues := make([]trackedIssue, 0, len(raw))
	for _, r := range raw {
		pending := slices.ContainsFunc(r.Labels, func(l ghLabel) bool { return l.Name == AlertPendingLabel })
		is, ok := parseTrackedIssue(r.Number, r.URL, r.Body, pending)
		if !ok {
			log.Warnf("Issue #%d has the %s label but no marker; leaving it alone", r.Number, AlertLabel)
			continue
		}
		issues = append(issues, is)
	}
	return issues, nil
}

func ensureAlertLabels(scope string) error {
	for _, l := range []struct{ name, description string }{
		{AlertLabel, "Tracks a blocking dependency vulnerability; opened and closed by the CVE alerts workflow"},
		{AlertPendingLabel, "The CVE alerts workflow has not announced this alert yet"},
		{scopeLabel(scope), "CVE alert on the " + scope + " branch"},
	} {
		if _, err := ghOutput("", "label", "create", l.name, "--color", "B60205", "--description", l.description, "--force"); err != nil {
			return fmt.Errorf("failed to create the %s label: %w", l.name, err)
		}
	}
	return nil
}

func createAlertIssue(a *Alert, scope string) error {
	title := fmt.Sprintf("Vulnerable dependency: %s (%s)", a.Package, a.Ecosystem)
	if a.Ecosystem == "Node.js" {
		title = "Node.js runtime security updates"
	}
	if scope != mainScope {
		title += " on " + scope
	}
	out, err := ghOutput(renderAlertBody(*a), "issue", "create",
		"--title", title,
		"--label", AlertLabel,
		"--label", scopeLabel(scope),
		"--label", AlertPendingLabel,
		"--body-file", "-",
	)
	if err != nil {
		return fmt.Errorf("failed to open an issue for %s: %w", a.Key, err)
	}
	// gh prints the new issue's URL, which ends in its number.
	a.IssueURL = strings.TrimSpace(out)
	n, err := strconv.Atoi(path.Base(a.IssueURL))
	if err != nil {
		return fmt.Errorf("unexpected gh issue create output %q", a.IssueURL)
	}
	a.Issue = n
	log.Infof("Opened issue #%d for %s", a.Issue, a.Key)
	return nil
}

// ghOutput runs a gh command, feeding stdin when it is non-empty, and folds
// gh's stderr into the error since it holds the useful message.
func ghOutput(stdin string, args ...string) (string, error) {
	cmd := exec.Command("gh", args...)
	if stdin != "" {
		cmd.Stdin = strings.NewReader(stdin)
	}
	out, err := cmd.Output()
	if exitErr, ok := err.(*exec.ExitError); ok {
		return "", fmt.Errorf("%w: %s", err, strings.TrimSpace(string(exitErr.Stderr)))
	}
	return string(out), err
}

func appendUnique(list []string, values ...string) []string {
	for _, v := range values {
		if v != "" && !slices.Contains(list, v) {
			list = append(list, v)
		}
	}
	return list
}
