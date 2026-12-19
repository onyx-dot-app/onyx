package audit

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
)

func TestGroupAlerts_mergesSourcesPerPackage(t *testing.T) {
	findings := []Finding{
		{ID: "GHSA-next-a", Ecosystem: "npm", Package: "next", Version: "16.3.3", Severity: SeverityCritical, Source: SourceOSV, Manifest: "web/bun.lock"},
		{ID: "CVE-2026-1", Aliases: []string{"GHSA-next-a", "CVE-2026-1"}, Ecosystem: "npm", Package: "next", Severity: SeverityCritical, Title: "RCE", Source: SourceDependabot, FixedIn: "16.3.6", Manifest: "sandbox/package.json"},
		{ID: "GHSA-next-b", Ecosystem: "npm", Package: "next", Version: "16.2.9", Severity: SeverityCritical, FixedIn: "16.3.4", Manifest: "sandbox/bun.lock"},
		{ID: "GHSA-req", Ecosystem: "pip", Package: "Requests", Severity: SeverityCritical, FixedIn: "2.32.0"},
		{ID: "PYSEC-1", Aliases: []string{"GHSA-req"}, Ecosystem: "PyPI", Package: "requests", Version: "2.31.0", Severity: SeverityCritical},
		// The third record links the first two, so all three are one advisory.
		{ID: "GHSA-a", Ecosystem: "npm", Package: "lodash", Severity: SeverityCritical},
		{ID: "CVE-b", Ecosystem: "npm", Package: "lodash", Severity: SeverityCritical},
		{ID: "PYSEC-c", Aliases: []string{"GHSA-a", "CVE-b"}, Ecosystem: "npm", Package: "lodash", Severity: SeverityCritical},
	}
	scanned := []Finding{
		{ID: "OSV-2026-9", Aliases: []string{"GHSA-next-b"}, Ecosystem: "npm", Package: "next", Severity: SeverityLow},
		{ID: "GHSA-other", Ecosystem: "npm", Package: "next", Severity: SeverityLow},
		{ID: "GHSA-a", Ecosystem: "npm", Package: "lodash", Severity: SeverityLow},
	}

	got := groupAlerts(findings, scanned, "main", nil)

	want := []Alert{
		{
			Key: "PyPI/requests", Ecosystem: "PyPI", Package: "requests",
			Advisories: []Advisory{{ID: "GHSA-req", Aliases: []string{"PYSEC-1"}, Severity: SeverityCritical, FixedIn: "2.32.0"}},
			Versions:   []string{"2.31.0"},
			Branch:     "cve-alerts/main/PyPI/requests-4238921e",
		},
		{
			Key: "npm/lodash", Ecosystem: "npm", Package: "lodash",
			Advisories: []Advisory{{ID: "GHSA-a", Aliases: []string{"PYSEC-c", "CVE-b"}, Severity: SeverityCritical}},
			Branch:     "cve-alerts/main/npm/lodash-ce6919c5",
		},
		{
			Key: "npm/next", Ecosystem: "npm", Package: "next",
			Advisories: []Advisory{
				{ID: "GHSA-next-a", Aliases: []string{"CVE-2026-1"}, Severity: SeverityCritical, Title: "RCE", FixedIn: "16.3.6"},
				{ID: "GHSA-next-b", Aliases: []string{"OSV-2026-9"}, Severity: SeverityCritical, FixedIn: "16.3.4"},
			},
			Versions:  []string{"16.2.9", "16.3.3"},
			Manifests: []string{"sandbox/bun.lock", "sandbox/package.json", "web/bun.lock"},
			Branch:    "cve-alerts/main/npm/next-df6d942f",
		},
	}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("groupAlerts mismatch\n got: %+v\nwant: %+v", got, want)
	}
}

func TestAlertBranch_keepsKeysGitSafe(t *testing.T) {
	for key, want := range map[string]string{
		"npm/@radix-ui/react-slider": "cve-alerts/release/v4.8/npm/radix-ui/react-slider-2b362228",
		"Debian:13/libc6":            "cve-alerts/release/v4.8/Debian-13/libc6-51735b0c",
		"GitHub Actions/actions/foo": "cve-alerts/release/v4.8/GitHub-Actions/actions/foo-6e197ae6",
	} {
		if got := alertBranch("release/v4.8", key); got != want {
			t.Errorf("alertBranch(%q) = %q, want %q", key, got, want)
		}
	}
}

func TestPlanAlerts(t *testing.T) {
	alerts := []Alert{
		{Key: "npm/new", Advisories: []Advisory{{ID: "GHSA-1"}}},
		{Key: "npm/known", Advisories: []Advisory{{ID: "GHSA-2"}}},
		{Key: "npm/grew", Advisories: []Advisory{{ID: "GHSA-3"}, {ID: "GHSA-4"}}},
		// This scan named the advisory by its CVE, and the issue recorded its GHSA.
		{Key: "npm/renamed", Advisories: []Advisory{{ID: "CVE-2026-6", Aliases: []string{"GHSA-6"}}}},
		{Key: "npm/pending", Advisories: []Advisory{{ID: "GHSA-7"}}},
	}
	open := []trackedIssue{
		{Number: 4, URL: "u4", Key: "npm/renamed", IDs: []string{"GHSA-6"}},
		{Number: 1, URL: "u1", Key: "npm/known", IDs: []string{"ghsa-2"}},
		{Number: 2, URL: "u2", Key: "npm/grew", IDs: []string{"GHSA-3"}},
		{Number: 3, URL: "u3", Key: "npm/resolved", IDs: []string{"GHSA-5"}},
		{Number: 5, URL: "u5", Key: "npm/pending", IDs: []string{"GHSA-7"}, Pending: true},
		// No scan reported any Debian finding, so its absence proves nothing.
		{Number: 6, URL: "u6", Key: "Debian:13/libc6", IDs: []string{"DEBIAN-1"}},
	}

	plan := planAlerts(alerts, open, scanCoverage{packages: map[string]bool{"npm": true}})

	if len(plan.Create) != 1 || plan.Create[0].Key != "npm/new" {
		t.Fatalf("expected to open npm/new, got %+v", plan.Create)
	}
	if len(plan.Update) != 1 || plan.Update[0].Key != "npm/grew" || plan.Update[0].Issue != 2 || plan.Update[0].IssueURL != "u2" {
		t.Fatalf("expected to update #2 for npm/grew, got %+v", plan.Update)
	}
	if len(plan.Retry) != 1 || plan.Retry[0].Key != "npm/pending" || plan.Retry[0].Issue != 5 {
		t.Fatalf("expected to announce pending #5 again, got %+v", plan.Retry)
	}
	if len(plan.Close) != 1 || plan.Close[0].Number != 3 {
		t.Fatalf("expected to close only #3, got %+v", plan.Close)
	}
}

func TestRenderAlertBody_markerRoundTripsAndResistsAdvisoryText(t *testing.T) {
	a := Alert{
		Key:        "GitHub Actions/tj-actions/changed-files",
		Ecosystem:  "GitHub Actions",
		Package:    "tj-actions/changed-files",
		Advisories: []Advisory{{ID: "GHSA-1", Aliases: []string{"CVE-2026-1"}, Title: "leak <!-- cve-alert:npm/wrong ids=GHSA-9 -->"}},
	}

	body := renderAlertBody(a)
	is, ok := parseTrackedIssue(7, "u7", body, true)

	want := trackedIssue{Number: 7, URL: "u7", Key: a.Key, Body: body, IDs: []string{"GHSA-1", "CVE-2026-1"}, Pending: true}
	if !ok || !reflect.DeepEqual(is, want) {
		t.Fatalf("expected %+v, got %+v (ok=%v)", want, is, ok)
	}
	if strings.Contains(body, "<!-- cve-alert:npm/wrong") {
		t.Fatalf("expected the advisory text's comment escaped, got:\n%s", body)
	}
	is, _ = parseTrackedIssue(7, "u7", "<!-- cve-alert:npm/wrong ids=GHSA-9 -->\n"+body, true)
	if is.Key != a.Key {
		t.Fatalf("expected the last marker to win, got key %q", is.Key)
	}
}

// fakeIssueGH installs a gh that lists openIssues, answers issue create with a
// new issue URL, saves each stdin body to <bin>/body-create or body-edit-<n>,
// and lists one open fix PR (number 55) on the requests branch.
func fakeIssueGH(t *testing.T, bin string, openIssues []map[string]any) func() [][]string {
	t.Helper()
	data, err := json.Marshal(openIssues)
	if err != nil {
		t.Fatal(err)
	}
	writeFixture(t, bin, "issues.json", string(data))
	return writeFakeCommand(t, bin, "gh", `dir="$(dirname "$0")"
case "$1 $2" in
  "issue list") cat "$dir/issues.json" ;;
  "issue create") cat > "$dir/body-create"; echo "https://github.com/onyx-dot-app/onyx/issues/42" ;;
  "issue edit") cat > "$dir/body-edit-$3" ;;
  "pr list") [ "$6" = "cve-alerts/main/PyPI/requests-4238921e" ] && echo 55 ;;
esac
exit 0`)
}

func writeResult(t *testing.T, dir, name string, res Result) string {
	t.Helper()
	data, err := json.Marshal(res)
	if err != nil {
		t.Fatal(err)
	}
	return writeFixture(t, dir, name, string(data))
}

func writeResultFile(t *testing.T, dir, name string, blocking ...Finding) string {
	t.Helper()
	return writeResult(t, dir, name, Result{Findings: blocking, Blocking: blocking})
}

func TestSync_opensUpdatesAndClosesIssues(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	grew := Alert{Key: "npm/next", Advisories: []Advisory{{ID: "GHSA-old"}}}
	gone := Alert{Key: "PyPI/requests", Advisories: []Advisory{{ID: "GHSA-req"}}}
	ghArgs := fakeIssueGH(t, bin, []map[string]any{
		{"number": 7, "url": "https://github.com/onyx-dot-app/onyx/issues/7", "body": renderAlertBody(grew)},
		{"number": 8, "url": "https://github.com/onyx-dot-app/onyx/issues/8", "body": renderAlertBody(gone)},
		{"number": 9, "url": "https://github.com/onyx-dot-app/onyx/issues/9", "body": "labelled by hand, no marker"},
	})
	dir := t.TempDir()
	blocking := []Finding{
		{ID: "GHSA-old", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
		{ID: "GHSA-new", Ecosystem: "npm", Package: "next", Severity: SeverityCritical, Title: "RCE | next/og", URL: "https://osv.dev/vulnerability/GHSA-new"},
	}
	// A non-blocking PyPI finding shows the scan covered PyPI, so the missing
	// requests finding means it was fixed.
	deps := writeResult(t, dir, "deps.json", Result{
		Findings: append(slices.Clone(blocking), Finding{ID: "GHSA-low", Ecosystem: "PyPI", Package: "urllib3", Severity: SeverityLow}),
		Blocking: blocking,
	})
	image := writeResultFile(t, dir, "image.json",
		Finding{ID: "DEBIAN-CVE-1", Ecosystem: "Debian:13", Package: "libc6", Version: "2.41-12", Severity: SeverityCritical, Manifest: "docker.io/onyxdotapp/onyx-backend:edge"},
	)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps, image}, Scope: "main"})
	alerts := res.Announce
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}

	var keys []string
	for _, a := range alerts {
		keys = append(keys, a.Key)
	}
	if !reflect.DeepEqual(keys, []string{"Debian:13/libc6", "npm/next"}) {
		t.Fatalf("expected alerts for the new package and the new advisory, got %v", keys)
	}
	if alerts[0].Issue != 42 || alerts[0].IssueURL != "https://github.com/onyx-dot-app/onyx/issues/42" {
		t.Fatalf("expected the opened issue on the new alert, got #%d %q", alerts[0].Issue, alerts[0].IssueURL)
	}
	if alerts[1].Issue != 7 {
		t.Fatalf("expected the existing issue on the grown alert, got #%d", alerts[1].Issue)
	}

	wantGH := [][]string{
		{"issue", "list", "--label", AlertLabel, "--label", "cve-alert:main", "--state", "open", "--limit", "500", "--json", "number,url,body,labels"},
		{"label", "create", AlertLabel, "--color", "B60205", "--description", "Tracks a blocking dependency vulnerability; opened and closed by the CVE alerts workflow", "--force"},
		{"label", "create", AlertPendingLabel, "--color", "B60205", "--description", "The CVE alerts workflow has not announced this alert yet", "--force"},
		{"label", "create", "cve-alert:main", "--color", "B60205", "--description", "CVE alert on the main branch", "--force"},
		{"issue", "create", "--title", "Vulnerable dependency: libc6 (Debian:13)", "--label", AlertLabel, "--label", "cve-alert:main", "--label", AlertPendingLabel, "--body-file", "-"},
		{"issue", "edit", "7", "--add-label", AlertPendingLabel},
		{"issue", "edit", "7", "--body-file", "-"},
		{"pr", "list", "--state", "open", "--head", "cve-alerts/main/PyPI/requests-4238921e", "--json", "number", "--jq", ".[].number"},
		{"pr", "close", "55", "--comment", "This package no longer has a blocking finding: it was fixed or suppressed in the audit allowlist."},
		{"issue", "close", "8", "--comment", "This package no longer has a blocking finding: it was fixed or suppressed in the audit allowlist."},
	}
	if got := ghArgs(); !reflect.DeepEqual(got, wantGH) {
		t.Fatalf("gh calls mismatch\n got: %q\nwant: %q", got, wantGH)
	}

	// The refreshed body records both advisories, so the next sync stays quiet.
	edited, err := os.ReadFile(filepath.Join(bin, "body-edit-7"))
	if err != nil {
		t.Fatal(err)
	}
	is, ok := parseTrackedIssue(7, "", string(edited), false)
	if !ok || is.Key != "npm/next" || !reflect.DeepEqual(is.IDs, []string{"GHSA-new", "GHSA-old"}) {
		t.Fatalf("expected the marker to record both advisories, got %+v (ok=%v)", is, ok)
	}
	if !strings.Contains(string(edited), `RCE \| next/og`) {
		t.Fatalf("expected the pipe in the summary escaped for the table, got:\n%s", edited)
	}
}

func TestSync_returnsRecordedAlertsAfterAFailedChange(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	writeFixture(t, bin, "issues.json", "[]")
	writeFakeCommand(t, bin, "gh", `case "$1 $2" in
  "issue list") cat "$(dirname "$0")/issues.json" ;;
  "issue create")
    cat > /dev/null
    case "$4" in *broken*) echo "HTTP 502" >&2; exit 1 ;; esac
    echo "https://github.com/onyx-dot-app/onyx/issues/42" ;;
esac`)
	deps := writeResultFile(t, t.TempDir(), "deps.json",
		Finding{ID: "GHSA-1", Ecosystem: "npm", Package: "broken", Severity: SeverityCritical},
		Finding{ID: "GHSA-2", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
	)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}})
	alerts := res.Announce

	if err == nil || !strings.Contains(err.Error(), "HTTP 502") {
		t.Fatalf("expected the failed create in the error, got %v", err)
	}
	if len(alerts) != 1 || alerts[0].Key != "npm/next" || alerts[0].Issue != 42 {
		t.Fatalf("expected the alert whose issue was opened, got %+v", alerts)
	}
}

// TestSync_reportsEachFailedGhCall makes one gh subcommand fail per case
// and checks the sync names it, keeps going, and still returns what it recorded.
func TestSync_reportsEachFailedGhCall(t *testing.T) {
	open := []map[string]any{
		{"number": 7, "url": "u7", "body": renderAlertBody(Alert{Key: "npm/next", Advisories: []Advisory{{ID: "GHSA-old"}}})},
		{"number": 8, "url": "u8", "body": renderAlertBody(Alert{Key: "PyPI/requests", Advisories: []Advisory{{ID: "GHSA-req"}}})},
	}
	openJSON, err := json.Marshal(open)
	if err != nil {
		t.Fatal(err)
	}
	cases := []struct {
		fail string // "<verb> <noun>" that exits 1, or a special script
		want string
	}{
		{"label create", "failed to create the cve-alert label"},
		{"issue edit", "failed to mark issue #7 pending"},
		{"issue edit --body-file", "failed to update issue #7"},
		{"pr list", "failed to find the fix PR for PyPI/requests"},
		{"pr close", "failed to close fix PR #55 for PyPI/requests"},
		{"issue close", "failed to close issue #8"},
		{"issue create", "failed to open an issue for Debian:13/libc6"},
	}
	for _, tc := range cases {
		t.Run(tc.fail, func(t *testing.T) {
			bin := fakeBinDir(t)
			chdirNewRepo(t)
			writeFixture(t, bin, "issues.json", string(openJSON))
			writeFixture(t, bin, "fail.txt", tc.fail)
			writeFakeCommand(t, bin, "gh", `dir="$(dirname "$0")"
if [ "$1 $2" = "$(cat "$dir/fail.txt")" ] || [ "$1 $2 $4" = "$(cat "$dir/fail.txt")" ]; then echo "boom" >&2; exit 1; fi
case "$1 $2" in
  "issue list") cat "$dir/issues.json" ;;
  "issue create") cat > /dev/null; echo "https://github.com/onyx-dot-app/onyx/issues/42" ;;
  "issue edit") cat > /dev/null ;;
  "pr list") [ "$6" = "cve-alerts/main/PyPI/requests-4238921e" ] && echo 55 ;;
esac
exit 0`)
			deps := writeResult(t, t.TempDir(), "deps.json", Result{
				Findings: []Finding{{ID: "GHSA-low", Ecosystem: "PyPI", Package: "urllib3", Severity: SeverityLow}},
				Blocking: []Finding{
					{ID: "GHSA-old", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
					{ID: "GHSA-new", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
					{ID: "DEBIAN-1", Ecosystem: "Debian:13", Package: "libc6", Severity: SeverityCritical},
				},
			})

			_, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}})
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("expected an error containing %q, got %v", tc.want, err)
			}
		})
	}
}

func TestSync_inputErrors(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	dir := t.TempDir()
	allowlist := writeFixture(t, dir, "ignores.json", `{"ignores":[]}`)
	deps := writeResultFile(t, dir, "deps.json", Finding{ID: "GHSA-1", Ecosystem: "npm", Package: "next", Severity: SeverityCritical})

	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{filepath.Join(dir, "missing.json")}, IgnoreURL: allowlist}); err == nil {
		t.Fatal("expected a missing result file to fail")
	}
	bad := writeFixture(t, dir, "bad.json", "{not json")
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{bad}, IgnoreURL: allowlist}); err == nil || !strings.Contains(err.Error(), "failed to parse audit result") {
		t.Fatalf("expected a parse error, got %v", err)
	}

	writeFakeCommand(t, bin, "gh", "echo 'not json'")
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, IgnoreURL: allowlist}); err == nil || !strings.Contains(err.Error(), "failed to parse cve-alert issues") {
		t.Fatalf("expected an issue list parse error, got %v", err)
	}
	writeFakeCommand(t, bin, "gh", "echo 'HTTP 500' >&2; exit 1")
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, IgnoreURL: allowlist}); err == nil || !strings.Contains(err.Error(), "failed to list cve-alert issues") {
		t.Fatalf("expected an issue list error, got %v", err)
	}
	writeFakeCommand(t, bin, "gh", `case "$1 $2" in "issue list") echo '[]' ;; "issue create") cat > /dev/null; echo "not a url" ;; esac; exit 0`)
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, IgnoreURL: allowlist}); err == nil || !strings.Contains(err.Error(), "unexpected gh issue create output") {
		t.Fatalf("expected a bad create output error, got %v", err)
	}
}

func TestSync_dryRunLogsEveryPlannedChange(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	grown := renderAlertBody(Alert{Key: "npm/next", Advisories: []Advisory{{ID: "GHSA-old"}}})
	pending := renderAlertBody(Alert{Key: "npm/react", Advisories: []Advisory{{ID: "GHSA-r"}}})
	gone := renderAlertBody(Alert{Key: "npm/left-pad", Advisories: []Advisory{{ID: "GHSA-gone"}}})
	fakeIssueGH(t, bin, []map[string]any{
		{"number": 1, "url": "u1", "body": grown},
		{"number": 2, "url": "u2", "body": pending, "labels": []map[string]string{{"name": AlertPendingLabel}}},
		{"number": 3, "url": "u3", "body": gone},
	})
	deps := writeResultFile(t, t.TempDir(), "deps.json",
		Finding{ID: "GHSA-old", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
		Finding{ID: "GHSA-new", Ecosystem: "npm", Package: "next", Severity: SeverityCritical, URL: "https://osv.dev/vulnerability/GHSA-new"},
		Finding{ID: "GHSA-r", Ecosystem: "npm", Package: "react", Severity: SeverityCritical},
	)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, DryRun: true})
	alerts := res.Announce
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}
	var reasons []AlertReason
	for _, a := range alerts {
		reasons = append(reasons, a.Reason)
	}
	if !reflect.DeepEqual(reasons, []AlertReason{AlertGrown, AlertRetry}) {
		t.Fatalf("expected a grown and a retried alert, got %+v", alerts)
	}
}

func TestSync_keepOpenClosesNothing(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	gone := Alert{Key: "npm/left-pad", Advisories: []Advisory{{ID: "GHSA-gone"}}}
	ghArgs := fakeIssueGH(t, bin, []map[string]any{
		{"number": 3, "url": "u3", "body": renderAlertBody(gone)},
	})
	// An npm finding covers npm, which would close #3 on a complete run.
	deps := writeResultFile(t, t.TempDir(), "deps.json",
		Finding{ID: "GHSA-new", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
	)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, KeepOpen: true})
	alerts := res.Announce
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}
	if len(alerts) != 1 || alerts[0].Key != "npm/next" {
		t.Fatalf("expected the new alert, got %+v", alerts)
	}
	for _, call := range ghArgs() {
		if call[1] == "close" {
			t.Fatalf("expected no issue closed with a scan skipped, got gh %q", call)
		}
	}
}

func TestSync_appliesTheAllowlist(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	ghArgs := fakeIssueGH(t, bin, []map[string]any{
		{"number": 8, "url": "u8", "body": renderAlertBody(Alert{Key: "npm/next", Advisories: []Advisory{{ID: "GHSA-next"}}})},
	})
	// The scan ran without the allowlist, so the result still blocks on it.
	blocking := []Finding{
		{ID: "GHSA-next", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
		{ID: "GHSA-flask", Aliases: []string{"GHSA-flask"}, Ecosystem: "pip", Package: "flask", Severity: SeverityCritical, Source: SourceDependabot},
	}
	// Only OSV's non-blocking record knows the PYSEC alias the allowlist names.
	// Grouping carries it to Dependabot's blocking copy.
	deps := writeResult(t, t.TempDir(), "deps.json", Result{
		Findings: append(slices.Clone(blocking), Finding{ID: "PYSEC-flask", Aliases: []string{"GHSA-flask"}, Ecosystem: "PyPI", Package: "flask", Severity: SeverityModerate}),
		Blocking: blocking,
	})
	allowlist := writeFixture(t, t.TempDir(), "ignores.json", `{"ignores":[{"id":"GHSA-next","reason":"not reachable"},{"id":"PYSEC-flask","reason":"not reachable"}]}`)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, IgnoreURL: allowlist})
	alerts := res.Announce
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}
	if len(alerts) != 0 {
		t.Fatalf("expected no alerts for a suppressed advisory, got %+v", alerts)
	}
	calls := ghArgs()
	if last := calls[len(calls)-1]; last[0] != "issue" || last[1] != "close" || last[2] != "8" {
		t.Fatalf("expected the suppressed package's issue closed, got %q", calls)
	}

	_, err = Sync(SyncAlertsOptions{ResultFiles: []string{deps}, IgnoreURL: filepath.Join(t.TempDir(), "missing.json")})
	if err == nil || !strings.Contains(err.Error(), "failed to fetch the allowlist") {
		t.Fatalf("expected an unreadable allowlist to fail the sync, got %v", err)
	}
}

func TestSync_failsAtTheIssueLimit(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	open := make([]map[string]any, alertIssueLimit)
	for i := range open {
		open[i] = map[string]any{"number": i + 1, "url": "u", "body": renderAlertBody(Alert{Key: "npm/p" + strconv.Itoa(i), Advisories: []Advisory{{ID: "GHSA-1"}}})}
	}
	ghArgs := fakeIssueGH(t, bin, open)
	deps := writeResultFile(t, t.TempDir(), "deps.json", Finding{ID: "GHSA-1", Ecosystem: "npm", Package: "next", Severity: SeverityCritical})

	_, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}})

	if err == nil || !strings.Contains(err.Error(), "the most a sync reads") {
		t.Fatalf("expected the sync to refuse a possibly truncated issue list, got %v", err)
	}
	if got := ghArgs(); len(got) != 1 {
		t.Fatalf("expected no issue changes, got %q", got)
	}
}

func TestSync_dryRunChangesNothing(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	ghArgs := fakeIssueGH(t, bin, []map[string]any{
		{"number": 8, "url": "u8", "body": renderAlertBody(Alert{Key: "PyPI/requests", Advisories: []Advisory{{ID: "GHSA-req"}}})},
	})
	deps := writeResultFile(t, t.TempDir(), "deps.json",
		Finding{ID: "GHSA-new", Ecosystem: "npm", Package: "next", Severity: SeverityCritical},
	)

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps}, DryRun: true})
	alerts := res.Announce
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}
	if len(alerts) != 1 || alerts[0].Key != "npm/next" || alerts[0].Issue != 0 {
		t.Fatalf("expected one unopened alert for npm/next, got %+v", alerts)
	}
	if got := ghArgs(); len(got) != 1 || got[0][1] != "list" {
		t.Fatalf("expected only the issue list call, got %q", got)
	}
}

func TestSync_failingListsEveryBlockingAlertWithItsImages(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	known := renderAlertBody(Alert{Key: "Debian:13/chromium", Advisories: []Advisory{{ID: "DEBIAN-CVE-1"}}})
	fakeIssueGH(t, bin, []map[string]any{{"number": 5, "url": "u5", "body": known}})
	dir := t.TempDir()
	chromium := Finding{ID: "DEBIAN-CVE-1", Ecosystem: "Debian:13", Package: "chromium", Severity: SeverityCritical}
	sandbox := writeResultFile(t, dir, "image-sandbox-runtime.json", chromium)
	container := writeResultFile(t, dir, "image-sandbox-container.json", chromium)
	rootfs := writeResultFile(t, dir, "image-sandbox-rootfs.json", chromium)
	backend := writeResultFile(t, dir, "image-backend.json", chromium)
	deps := writeResultFile(t, dir, "deps.json", Finding{ID: "GHSA-n", Ecosystem: "npm", Package: "next", Severity: SeverityCritical})

	res, err := Sync(SyncAlertsOptions{ResultFiles: []string{deps, sandbox, container, rootfs, backend}, DryRun: true})
	if err != nil {
		t.Fatalf("Sync: %v", err)
	}
	if len(res.Announce) != 1 || res.Announce[0].Key != "npm/next" {
		t.Fatalf("expected only the new package announced, got %+v", res.Announce)
	}
	if len(res.Failing) != 2 {
		t.Fatalf("expected both blocking packages failing, got %+v", res.Failing)
	}
	got := res.Failing[0]
	if got.Key != "Debian:13/chromium" || got.Issue != 5 || !reflect.DeepEqual(got.Advisories[0].Images, []string{"backend", "sandbox-container", "sandbox-rootfs", "sandbox-runtime"}) {
		t.Fatalf("expected the known alert with its issue and all images, got %+v", got)
	}
	if res.Failing[1].Advisories[0].Images != nil {
		t.Fatalf("a lockfile finding names no image, got %+v", res.Failing[1].Advisories[0].Images)
	}
}

func TestSync_closesIssuesOfCleanScannedPackages(t *testing.T) {
	for _, keepOpen := range []bool{false, true} {
		t.Run(strconv.FormatBool(keepOpen), func(t *testing.T) {
			bin := fakeBinDir(t)
			chdirNewRepo(t)
			calls := fakeIssueGH(t, bin, []map[string]any{
				{"number": 8, "url": "u8", "body": renderAlertBody(Alert{Key: "UnknownPackage/example"})},
				{"number": 9, "url": "u9", "body": renderAlertBody(Alert{Key: "UnknownPackage/unscanned"})},
				{"number": 10, "url": "u10", "body": renderAlertBody(Alert{Key: "PyPI/pillow"})},
			})
			file := writeResult(t, t.TempDir(), "image-sandbox-runtime.json", Result{ScannedPackages: []ScannedPackage{{Ecosystem: "UnknownPackage", Package: "example"}, {Ecosystem: "pip", Package: "Pillow"}}})
			if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{file}, KeepOpen: keepOpen}); err != nil {
				t.Fatal(err)
			}
			closed := []string{}
			for _, call := range calls() {
				if len(call) > 2 && call[0] == "issue" && call[1] == "close" {
					closed = append(closed, call[2])
				}
			}
			want := []string{}
			if !keepOpen {
				want = []string{"8", "10"}
			}
			if !reflect.DeepEqual(closed, want) {
				t.Fatalf("closed %v want %v", closed, want)
			}
		})
	}
}

func TestGroupAlertsKeepsBothImageAndLockfileOwners(t *testing.T) {
	image := Finding{ID: "CVE-test", Package: "example", Ecosystem: "npm", Image: "dhi.io/node:24-dev@sha256:a", Severity: SeverityCritical}
	named := image
	named.Image = "sandbox-npm"
	lockfile := image
	lockfile.Image = ""
	lockfile.Manifest = "web/bun.lock"
	for _, tc := range []struct {
		findings []Finding
		only     bool
		pinned   bool
	}{
		{[]Finding{named}, true, false},
		{[]Finding{image}, true, true},
		{[]Finding{named, image}, true, true},
		{[]Finding{lockfile, named}, false, false},
		{[]Finding{lockfile, image}, false, true},
		{[]Finding{lockfile}, false, false},
	} {
		got := groupAlerts(tc.findings, nil, "main", nil)[0]
		if got.ImageOnly != tc.only || got.PinnedImagesOnly != (tc.only && tc.pinned) || (len(got.PinnedImages) > 0) != tc.pinned || slices.Contains(got.ImageFamilies, "node") != tc.pinned {
			t.Fatalf("wrong repair owners: %+v", got)
		}
	}
}

func TestTrackingIssueGrowsWhenAnotherImageShipsTheSameAdvisory(t *testing.T) {
	finding := Finding{ID: "CVE-fixture", Ecosystem: "npm", Package: "example", Image: "node:24@sha256:aaa"}
	original := groupAlerts([]Finding{finding}, nil, "main", nil)[0]
	issue, ok := parseTrackedIssue(1, "url", renderAlertBody(original), false)
	if !ok {
		t.Fatal("could not read tracking issue")
	}
	finding.Image = "node:24@sha256:bbb"
	rotated := groupAlerts([]Finding{finding}, nil, "main", nil)
	if got := planAlerts(rotated, []trackedIssue{issue}, scanCoverage{}); len(got.Known) != 1 {
		t.Fatalf("digest rotation generated an update: %+v", got)
	}
	other := finding
	other.Image = "dhi.io/node:24-dev@sha256:ccc"
	grown := groupAlerts([]Finding{finding, other}, nil, "main", nil)
	if got := planAlerts(grown, []trackedIssue{issue}, scanCoverage{}); len(got.Update) != 1 {
		t.Fatalf("new affected image went unreported: %+v", got)
	}
	body := renderAlertBody(grown[0])
	if !strings.Contains(body, other.Image) {
		t.Fatalf("image missing from issue: %s", body)
	}
	updated, ok := parseTrackedIssue(1, "url", body, false)
	if !ok || len(planAlerts(grown, []trackedIssue{updated}, scanCoverage{}).Known) != 1 {
		t.Fatal("updated issue did not settle")
	}
}

func TestSync_requiresAffectedImageReportsBeforeClosing(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	dir := t.TempDir()
	f := Finding{ID: "GHSA-1", Ecosystem: "PyPI", Package: "requests", Severity: SeverityCritical}
	rootfs := writeResultFile(t, dir, "image-sandbox-rootfs.json", f)
	container := writeResultFile(t, dir, "image-sandbox-container.json", f)
	syncIssue := func(body string, files ...string) (SyncResult, [][]string) {
		t.Helper()
		var issues []map[string]any
		if body != "" {
			issues = append(issues, map[string]any{"number": 7, "url": "u7", "body": body})
		}
		calls := fakeIssueGH(t, bin, issues)
		prior := len(calls())
		result, err := Sync(SyncAlertsOptions{ResultFiles: files})
		if err != nil {
			t.Fatal(err)
		}
		return result, calls()[prior:]
	}
	body := func(name string) string {
		t.Helper()
		b, err := os.ReadFile(filepath.Join(bin, name))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	syncIssue("", rootfs)
	created := body("body-create")
	f.ID = "GHSA-2"
	other := writeResultFile(t, dir, "image-sandbox-runtime.json", f)
	legacy := writeResultFile(t, dir, "image-sandbox.json", f)
	syncIssue("", legacy)
	legacyIssue := body("body-create")
	writeResultFile(t, dir, "image-sandbox.json")
	syncIssue(created, other)
	edited := body("body-edit-7")
	// An existing issue also needs coverage recorded when a scan finds the
	// same advisory in another image. This must not trigger a second alert.
	res, _ := syncIssue("Existing issue\n<!-- cve-alert:PyPI/requests ids=GHSA-1,GHSA-old -->", container)
	if len(res.Announce) != 0 {
		t.Fatalf("unexpected second announcement: %+v", res.Announce)
	}
	upgraded := body("body-edit-7")
	if !strings.HasPrefix(upgraded, "Existing issue\n<!-- cve-alert:PyPI/requests ids=GHSA-1,GHSA-old -->\n<!-- cve-reports:") {
		t.Fatalf("refresh lost previous evidence: %s", upgraded)
	}

	// The older workflow can still report another PyPI package.
	deps := writeResult(t, dir, "deps.json", Result{Findings: []Finding{{Ecosystem: "PyPI", Package: "flask"}}})
	for _, file := range []string{container, rootfs, other} {
		writeResultFile(t, dir, filepath.Base(file))
	}
	for _, tc := range []struct {
		body       string
		files      []string
		wantClosed bool
	}{
		{legacyIssue, []string{deps, other, rootfs}, false},
		{legacyIssue, []string{deps, other, container}, false},
		{legacyIssue, []string{deps, container, rootfs}, false},
		{legacyIssue, []string{deps, other, container, rootfs}, true},
		{created, []string{deps}, false},
		{edited, []string{deps, other}, false},
		{edited, []string{deps, rootfs, legacy}, false},
		{edited, []string{deps, rootfs, other}, true},
		{upgraded, []string{deps}, false},
		{upgraded, []string{deps, container}, true},
	} {
		_, calls := syncIssue(tc.body, tc.files...)
		for _, kind := range []string{"issue", "pr"} {
			closed := slices.ContainsFunc(calls, func(call []string) bool { return call[0] == kind && call[1] == "close" })
			if closed != tc.wantClosed {
				t.Errorf("%s closed=%t, want %t with files %v", kind, closed, tc.wantClosed, tc.files)
			}
		}
	}
}

func TestSyncPartialGrowthKeepsEarlierEvidence(t *testing.T) {
	bin := fakeBinDir(t)
	chdirNewRepo(t)
	dir := t.TempDir()
	f := Finding{ID: "GHSA-1", Ecosystem: "npm", Package: "example", Image: "node:24@sha256:abc", Severity: SeverityCritical}
	node := writeResultFile(t, dir, "image-node-images.json", f)
	f.ID = "GHSA-2"
	f.Image = ""
	app := writeResultFile(t, dir, "deps.json", f)
	read := func(name string) string {
		b, err := os.ReadFile(filepath.Join(bin, name))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	fakeIssueGH(t, bin, nil)
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{node}}); err != nil {
		t.Fatal(err)
	}
	original := read("body-create")
	syncIssue := func(body string, partial bool, files ...string) SyncResult {
		t.Helper()
		fakeIssueGH(t, bin, []map[string]any{{"number": 7, "url": "u7", "body": body, "labels": []map[string]string{{"name": AlertPendingLabel}}}})
		res, err := Sync(SyncAlertsOptions{ResultFiles: files, KeepOpen: partial})
		if err != nil {
			t.Fatal(err)
		}
		return res
	}
	for _, partial := range []bool{false, true} {
		if res := syncIssue(original, partial, app); len(res.Announce) != 0 || len(res.Failing) != 1 {
			t.Errorf("incomplete scan scheduled a replacement: %+v", res)
		}
	}
	refreshed := read("body-edit-7")
	is, ok := parseTrackedIssue(7, "u7", refreshed, true)
	if !ok || !slices.Equal(is.IDs, []string{"GHSA-1"}) || !slices.Equal(is.Reports, []string{"deps", "node-images"}) || !strings.Contains(refreshed, "node:24@sha256:abc") {
		t.Errorf("lost evidence: %s", refreshed)
	}
	if res := syncIssue(refreshed, true, node, app); len(res.Announce) != 0 {
		t.Error("failed job retried an existing fix")
	}
	if res := syncIssue(refreshed, false, node, app); len(res.Announce) != 1 || len(res.Announce[0].Advisories) != 2 {
		t.Fatalf("complete scan did not recover both findings: %+v", res)
	}
	final := read("body-edit-7")
	if !strings.Contains(final, "<!-- cve-alert:npm/example ids=GHSA-1,GHSA-2 images=node:24 -->") {
		t.Fatalf("old scanner cannot identify issue: %s", final)
	}
	clean := writeResult(t, dir, "deps.json", Result{Findings: []Finding{{Ecosystem: "npm", Package: "other"}}})
	calls := fakeIssueGH(t, bin, []map[string]any{{"number": 7, "body": final}})
	before := len(calls())
	if _, err := Sync(SyncAlertsOptions{ResultFiles: []string{clean}}); err != nil {
		t.Fatal(err)
	}
	for _, call := range calls()[before:] {
		if call[1] == "close" {
			t.Fatalf("closed without node report: %v", call)
		}
	}
}

func TestSyncRequeuesNewOwnersOnce(t *testing.T) {
	for _, first := range []string{"deps.json", "image-sandbox-npm.json"} {
		t.Run(first, func(t *testing.T) {
			bin := fakeBinDir(t)
			chdirNewRepo(t)
			dir := t.TempDir()
			f := Finding{ID: "GHSA-tar", Aliases: []string{"CVE-tar"}, Ecosystem: "npm", Package: "tar", Severity: SeverityCritical}
			app := writeResultFile(t, dir, "deps.json", f)
			f.ID = "CVE-tar"
			f.Aliases = []string{"GHSA-tar"}
			image := writeResultFile(t, dir, "image-sandbox-npm.json", f)
			syncIssue := func(body string, partial bool, files ...string) []Alert {
				t.Helper()
				var issues []map[string]any
				if body != "" {
					issues = append(issues, map[string]any{"number": 7, "body": body})
				}
				fakeIssueGH(t, bin, issues)
				res, err := Sync(SyncAlertsOptions{ResultFiles: files, KeepOpen: partial})
				if err != nil {
					t.Fatal(err)
				}
				return res.Announce
			}
			read := func(file string) string {
				t.Helper()
				b, err := os.ReadFile(filepath.Join(bin, file))
				if err != nil {
					t.Fatal(err)
				}
				return string(b)
			}
			legacy := "<!-- cve-alert:npm/tar ids=GHSA-tar -->"
			if got := syncIssue(legacy, false, filepath.Join(dir, first)); len(got) != 0 {
				t.Fatal("reannounced a legacy alert")
			}
			if got := syncIssue(read("body-edit-7"), false, app, image); len(got) != 1 {
				t.Fatal("legacy issue missed a new owner")
			}
			alerts := syncIssue("", true, filepath.Join(dir, first))
			if len(alerts) != 1 || alerts[0].ImageOnly != (first != "deps.json") {
				t.Fatalf("initial alert: %+v", alerts)
			}
			if got := syncIssue(read("body-create"), true, app, image); len(got) != 0 {
				t.Fatal("replaced work on partial scan")
			}
			got := syncIssue(read("body-edit-7"), false, app, image)
			if len(got) != 1 || got[0].Reason != AlertGrown || got[0].ImageOnly || len(got[0].Advisories) != 1 || !slices.Contains(got[0].Advisories[0].Images, "sandbox-npm") {
				t.Fatalf("missing mixed remediation: %+v", got)
			}
			if again := syncIssue(read("body-edit-7"), false, image, app); len(again) != 0 {
				t.Fatalf("duplicate remediation: %+v", again)
			}
		})
	}
}

func TestOwnersExcludeSuppressedAndNonblockingFindings(t *testing.T) {
	app := Finding{ID: "GHSA-app", Ecosystem: "npm", Package: "tar"}
	image := Finding{ID: "GHSA-image", Ecosystem: "npm", Package: "tar", Image: "sandbox-npm"}
	scanned := Finding{ID: "CVE-image", Aliases: []string{image.ID}, Ecosystem: "npm", Package: "tar"}
	for _, tc := range []struct{ ignore, owner string }{{app.ID, "image"}, {scanned.ID, "app"}} {
		got := groupAlerts([]Finding{app, image}, []Finding{scanned}, "main", []IgnoreEntry{{ID: tc.ignore}})
		if len(got) != 1 || !slices.Equal(got[0].owners(), []string{tc.owner}) {
			t.Fatalf("ignoring %s: %+v", tc.ignore, got)
		}
	}
}
