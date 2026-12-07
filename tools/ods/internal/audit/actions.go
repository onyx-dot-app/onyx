package audit

// GitHub Actions dependency audit.
//
// osv-scalibr's github/actions extractor can *discover* the actions referenced by
// .github/workflows/*.{yml,yaml}, but as of osv-scanner v2.4.0 the scanner cannot
// *match* them against advisories: semantic.Parse has no comparator for the
// "GitHub Actions" ecosystem, so IsAffected returns false for every action (in
// both online and offline modes). GitHub Actions advisories also carry only
// ECOSYSTEM version ranges (no enumerated versions, no affected commits), which
// OSV.dev's version-query endpoint cannot evaluate.
//
// We therefore use the extractor purely for discovery and do our own matching:
// query OSV.dev for advisories by action name, resolve each SHA-pinned ref to its
// release tag via the GitHub CLI (the security-recommended pinning style leaves us
// only a commit to work with), and evaluate the advisory's ECOSYSTEM ranges with a
// semver comparator. A pin we can't resolve to a comparable version is surfaced as
// an unverified (non-blocking) finding rather than silently dropped.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/charlievieth/fastwalk"
	cpb "github.com/google/osv-scalibr/binary/proto/config_go_proto"
	"github.com/google/osv-scalibr/extractor/filesystem"
	"github.com/google/osv-scalibr/extractor/filesystem/misc/githubactions"
	"github.com/google/osv-scalibr/purl"
	log "github.com/sirupsen/logrus"
	"gopkg.in/yaml.v3"

	"github.com/onyx-dot-app/onyx/tools/ods/internal/paths"
	"github.com/onyx-dot-app/onyx/tools/ods/internal/version"
)

const (
	actionsEcosystem = "GitHub Actions"
	osvQueryURL      = "https://api.osv.dev/v1/query"
)

type actionRef struct {
	Name     string // owner/repo
	Ref      string // git tag or 40-char commit SHA
	IsSHA    bool   // Ref is a full commit SHA (needs tag resolution to compare)
	Manifest string // repo-relative workflow path the ref came from
}

func scanActions(queryURL string, strict bool) ([]Finding, error) {
	root, err := paths.GitRoot()
	if err != nil {
		return nil, err
	}
	refs, err := extractActions(root, strict)
	if err != nil {
		return nil, err
	}
	refs = dedupeRefs(refs)
	if len(refs) == 0 {
		return nil, nil
	}

	client := &http.Client{Timeout: 30 * time.Second}

	advisories := make(map[string][]osvVuln)
	names := uniqueActionNames(refs)
	failed := 0
	for _, name := range names {
		vulns, err := queryActionAdvisories(client, queryURL, name)
		if err != nil && strict {
			return nil, fmt.Errorf("OSV query failed for action %s: %w", name, err)
		}
		if err != nil {
			log.Warnf("OSV query failed for action %s: %v", name, err)
			failed++
			continue
		}
		if len(vulns) > 0 {
			advisories[name] = vulns
		}
	}
	if failed > 0 && failed == len(names) {
		return nil, fmt.Errorf("all %d OSV.dev advisory queries failed", failed)
	}
	if len(advisories) == 0 {
		return nil, nil
	}

	tagCache := make(map[string][]ghTag)
	if strict {
		for _, ref := range refs {
			if _, ok := tagCache[ref.Name]; ok || !ref.IsSHA || len(advisories[ref.Name]) == 0 {
				continue
			}
			tags, err := resolveActionTags(ref.Name)
			if err != nil {
				return nil, fmt.Errorf("could not resolve tags for %s: %w", ref.Name, err)
			}
			tagCache[ref.Name] = tags
		}
	}
	var findings []Finding
	for _, ref := range refs {
		vulns := advisories[ref.Name]
		if len(vulns) == 0 {
			continue
		}
		version, resolved := actionVersion(ref, tagCache)
		for _, v := range vulns {
			if !resolved {
				findings = append(findings, actionFinding(ref, v, false))
				continue
			}
			if affectedByAdvisory(version, v) {
				findings = append(findings, actionFinding(ref, v, true))
			}
		}
	}
	return findings, nil
}

func extractActions(root string, strict bool) ([]actionRef, error) {
	ext, err := githubactions.New(&cpb.PluginConfig{})
	if err != nil {
		return nil, err
	}

	workflowRefs, err := extractWorkflowActions(ext, root, strict)
	if err != nil {
		return nil, err
	}
	compositeRefs, err := extractCompositeActions(ext, root, strict)
	if err != nil {
		return nil, err
	}
	return append(workflowRefs, compositeRefs...), nil
}

func extractWorkflowActions(ext filesystem.Extractor, root string, strict bool) ([]actionRef, error) {
	dir := filepath.Join(root, ".github", "workflows")
	entries, err := os.ReadDir(dir)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}

	var refs []actionRef
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		if suffix := filepath.Ext(e.Name()); suffix != ".yml" && suffix != ".yaml" {
			continue
		}
		path := filepath.Join(dir, e.Name())
		f, err := os.Open(path)
		if err != nil {
			return nil, err
		}
		manifest := filepath.ToSlash(filepath.Join(".github", "workflows", e.Name()))
		rs, err := usesFromReader(ext, path, f, manifest)
		_ = f.Close()
		if err != nil && strict {
			return nil, fmt.Errorf("unparseable workflow %s: %w", manifest, err)
		}
		if err != nil {
			log.Warnf("Skipping workflow %s: %v", e.Name(), err)
			continue
		}
		refs = append(refs, rs...)
	}
	return refs, nil
}

func extractCompositeActions(ext filesystem.Extractor, root string, strict bool) ([]actionRef, error) {
	dir := filepath.Join(root, ".github", "actions")
	if _, err := os.Stat(dir); os.IsNotExist(err) {
		return nil, nil
	}

	var refs []actionRef
	var mu sync.Mutex
	err := fastwalk.Walk(nil, dir, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() || (d.Name() != "action.yml" && d.Name() != "action.yaml") {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		manifest := path
		if rel, err := filepath.Rel(root, path); err == nil {
			manifest = rel
		}
		manifest = filepath.ToSlash(manifest)
		steps, err := compositeSteps(data)
		if err != nil && strict {
			return fmt.Errorf("unparseable composite action %s: %w", manifest, err)
		}
		if err != nil {
			log.Warnf("Skipping unparseable composite action %s: %v", manifest, err)
			return nil
		}
		if len(steps) == 0 {
			return nil
		}
		wrapped, err := yaml.Marshal(map[string]any{
			"jobs": map[string]any{"composite": map[string]any{"steps": steps}},
		})
		if err != nil {
			return err
		}
		rs, err := usesFromReader(ext, path, bytes.NewReader(wrapped), manifest)
		if err != nil && strict {
			return fmt.Errorf("unparseable composite action %s: %w", manifest, err)
		}
		if err != nil {
			log.Warnf("Skipping composite action %s: %v", manifest, err)
			return nil
		}
		mu.Lock()
		refs = append(refs, rs...)
		mu.Unlock()
		return nil
	})
	if err != nil {
		return nil, err
	}
	sort.Slice(refs, func(i, j int) bool {
		if refs[i].Manifest != refs[j].Manifest {
			return refs[i].Manifest < refs[j].Manifest
		}
		return refs[i].Name+"@"+refs[i].Ref < refs[j].Name+"@"+refs[j].Ref
	})
	return refs, nil
}

func compositeSteps(data []byte) ([]any, error) {
	var doc map[string]any
	if err := yaml.Unmarshal(data, &doc); err != nil {
		return nil, err
	}
	runs, ok := doc["runs"].(map[string]any)
	if !ok {
		return nil, nil
	}
	if using, _ := runs["using"].(string); !strings.EqualFold(using, "composite") {
		return nil, nil
	}
	steps, _ := runs["steps"].([]any)
	return steps, nil
}

func usesFromReader(ext filesystem.Extractor, path string, r io.Reader, manifest string) ([]actionRef, error) {
	inv, err := ext.Extract(context.Background(), &filesystem.ScanInput{Path: path, Reader: r})
	if err != nil {
		return nil, err
	}
	var refs []actionRef
	for _, pkg := range inv.Packages {
		if pkg.PURLType != purl.TypeGithub {
			continue
		}
		ref := actionRef{Name: pkg.Name, Ref: pkg.Version, Manifest: manifest}
		if pkg.SourceCode != nil && pkg.SourceCode.Commit != "" {
			ref.IsSHA = true
		}
		refs = append(refs, ref)
	}
	return refs, nil
}

func dedupeRefs(refs []actionRef) []actionRef {
	seen := make(map[string]bool, len(refs))
	out := refs[:0]
	for _, r := range refs {
		key := r.Name + "@" + r.Ref
		if seen[key] {
			continue
		}
		seen[key] = true
		out = append(out, r)
	}
	return out
}

func uniqueActionNames(refs []actionRef) []string {
	seen := make(map[string]bool, len(refs))
	var names []string
	for _, r := range refs {
		if seen[r.Name] {
			continue
		}
		seen[r.Name] = true
		names = append(names, r.Name)
	}
	return names
}

func actionVersion(ref actionRef, cache map[string][]ghTag) (string, bool) {
	if !ref.IsSHA {
		if version.IsSemverish(ref.Ref) {
			return version.Normalize(ref.Ref), true
		}
		return "", false
	}
	tags, ok := cache[ref.Name]
	if !ok {
		t, err := resolveActionTags(ref.Name)
		if err != nil {
			log.Warnf("Could not resolve tags for %s: %v", ref.Name, err)
		}
		tags = t
		cache[ref.Name] = tags
	}
	return versionForSHA(tags, ref.Ref)
}

type osvVuln struct {
	ID               string         `json:"id"`
	Aliases          []string       `json:"aliases"`
	Summary          string         `json:"summary"`
	Details          string         `json:"details"`
	Affected         []osvAffected  `json:"affected"`
	DatabaseSpecific map[string]any `json:"database_specific"`
}

type osvAffected struct {
	Package  osvPackage `json:"package"`
	Ranges   []osvRange `json:"ranges"`
	Versions []string   `json:"versions"`
}

type osvPackage struct {
	Ecosystem string `json:"ecosystem"`
	Name      string `json:"name"`
}

type osvRange struct {
	Type   string              `json:"type"`
	Events []map[string]string `json:"events"`
}

// queryActionAdvisories asks OSV.dev for advisories affecting an action, querying
// by name only. GitHub Actions advisories use ECOSYSTEM ranges OSV cannot match
// against a supplied version, so we fetch all of them and evaluate ranges locally.
func queryActionAdvisories(client *http.Client, queryURL, name string) ([]osvVuln, error) {
	payload, err := json.Marshal(map[string]any{
		"package": osvPackage{Ecosystem: actionsEcosystem, Name: name},
	})
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequest(http.MethodPost, queryURL, bytes.NewReader(payload))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")

	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("osv.dev returned status %d", resp.StatusCode)
	}

	var out struct {
		Vulns []osvVuln `json:"vulns"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&out); err != nil {
		return nil, err
	}
	return out.Vulns, nil
}

type ghTag struct {
	Name   string `json:"name"`
	Commit struct {
		SHA string `json:"sha"`
	} `json:"commit"`
}

func resolveActionTags(name string) ([]ghTag, error) {
	cmd := exec.Command("gh", "api",
		"repos/"+name+"/tags?per_page=100",
		"--paginate",
	)
	out, err := cmd.Output()
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			return nil, fmt.Errorf("%w: %s", err, strings.TrimSpace(string(exitErr.Stderr)))
		}
		return nil, err
	}
	tags, err := parseTagPages(out)
	if err != nil {
		return nil, fmt.Errorf("failed to parse tags for %s: %w", name, err)
	}
	return tags, nil
}

func parseTagPages(data []byte) ([]ghTag, error) {
	var tags []ghTag
	dec := json.NewDecoder(bytes.NewReader(data))
	for {
		var page []ghTag
		if err := dec.Decode(&page); err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			return nil, err
		}
		tags = append(tags, page...)
	}
	return tags, nil
}

func versionForSHA(tags []ghTag, sha string) (string, bool) {
	best := ""
	for _, t := range tags {
		if !strings.EqualFold(t.Commit.SHA, sha) {
			continue
		}
		v := version.Normalize(t.Name)
		if !version.IsSemverish(v) {
			continue
		}
		if best == "" || version.Compare(v, best) > 0 {
			best = v
		}
	}
	return best, best != ""
}

func affectedByAdvisory(ver string, v osvVuln) bool {
	for _, aff := range v.Affected {
		if !strings.EqualFold(aff.Package.Ecosystem, actionsEcosystem) {
			continue
		}
		for _, e := range aff.Versions {
			if version.Normalize(e) == ver {
				return true
			}
		}
		for _, r := range aff.Ranges {
			if r.Type != "ECOSYSTEM" && r.Type != "SEMVER" {
				continue
			}
			if inRange(ver, r.Events) {
				return true
			}
		}
	}
	return false
}

type rangeEvent struct {
	kind string
	ver  string
}

func inRange(target string, events []map[string]string) bool {
	var evs []rangeEvent
	for _, e := range events {
		for kind, ver := range e {
			evs = append(evs, rangeEvent{kind: kind, ver: ver})
		}
	}
	sort.SliceStable(evs, func(i, j int) bool {
		if evs[i].ver == evs[j].ver {
			return false
		}
		if evs[i].ver == "0" {
			return true
		}
		if evs[j].ver == "0" {
			return false
		}
		return version.Compare(evs[i].ver, evs[j].ver) < 0
	})

	affected := false
	for _, e := range evs {
		switch e.kind {
		case "introduced":
			if e.ver == "0" || version.Compare(target, e.ver) >= 0 {
				affected = true
			}
		case "fixed":
			if version.Compare(target, e.ver) >= 0 {
				affected = false
			}
		case "last_affected":
			if version.Compare(target, e.ver) > 0 {
				affected = false
			}
		}
	}
	return affected
}

func firstFixed(v osvVuln) string {
	fixed := ""
	for _, aff := range v.Affected {
		if !strings.EqualFold(aff.Package.Ecosystem, actionsEcosystem) {
			continue
		}
		for _, r := range aff.Ranges {
			for _, e := range r.Events {
				if f, ok := e["fixed"]; ok && f != "" {
					if fixed == "" || version.Compare(f, fixed) < 0 {
						fixed = f
					}
				}
			}
		}
	}
	return fixed
}

func actionFinding(ref actionRef, v osvVuln, confirmed bool) Finding {
	f := Finding{
		ID:        v.ID,
		Aliases:   v.Aliases,
		Ecosystem: actionsEcosystem,
		Package:   ref.Name,
		Version:   ref.Ref,
		Severity:  actionSeverity(v),
		Title:     actionTitle(v),
		URL:       osvBaseURL + v.ID,
		Source:    SourceActions,
		FixedIn:   firstFixed(v),
		Manifest:  ref.Manifest,
	}
	if !confirmed {
		f.Severity = SeverityUnknown
		f.Title = "unverified pin — " + f.Title
	}
	return f
}

func actionSeverity(v osvVuln) Severity {
	if v.DatabaseSpecific != nil {
		if label, ok := v.DatabaseSpecific["severity"].(string); ok {
			if s := ParseSeverity(label); s != SeverityUnknown {
				return s
			}
		}
	}
	return SeverityUnknown
}

func actionTitle(v osvVuln) string {
	if s := strings.TrimSpace(v.Summary); s != "" {
		return s
	}
	details := strings.TrimSpace(v.Details)
	if line, _, found := strings.Cut(details, "\n"); found {
		return strings.TrimSpace(line)
	}
	return details
}
