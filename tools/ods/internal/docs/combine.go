// Package docs builds the Mintlify documentation site in documentation/.
package docs

import (
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// Spec is the path of the public OpenAPI spec inside one version of the docs.
const Spec = "developers/api_reference/openapi.json"

var (
	versionDir = regexp.MustCompile(`^v([0-9]+)\.([0-9]+)$`)
	// A root-relative link or asset path right after a quote or an opening
	// parenthesis. A path that starts with "//" names another host.
	rootRef            = regexp.MustCompile(`(["'(])/([^\s"')#?]+)`)
	openAPIFrontmatter = regexp.MustCompile(`(?m)^(openapi:\s*["']?)(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)(\s)`)
	textSuffixes       = map[string]bool{".mdx": true, ".md": true, ".jsx": true, ".tsx": true, ".js": true, ".css": true}
	// Mintlify loads every docs.json and .css file in the tree, so an archived
	// copy keeps neither.
	siteFiles = []string{"docs.json", "style.css"}
)

// Combine copies the documentation/ tree of each vX.Y folder in versionsDir
// into one site at outDir. The newest version goes at the root, so its URLs do
// not change. Each older version goes under its own vX.Y/ folder and shows in
// the version picker. It returns the versions, newest first.
func Combine(versionsDir, outDir string) ([]string, error) {
	entries, err := os.ReadDir(versionsDir)
	if err != nil {
		return nil, err
	}
	type version struct {
		name         string
		major, minor int
	}
	var found []version
	for _, entry := range entries {
		m := versionDir.FindStringSubmatch(entry.Name())
		if m == nil {
			continue
		}
		if info, err := os.Stat(filepath.Join(versionsDir, entry.Name())); err != nil || !info.IsDir() {
			continue
		}
		major, _ := strconv.Atoi(m[1])
		minor, _ := strconv.Atoi(m[2])
		found = append(found, version{entry.Name(), major, minor})
	}
	if len(found) == 0 {
		return nil, fmt.Errorf("no vX.Y folders in %s", versionsDir)
	}
	if _, err := os.Stat(outDir); err == nil {
		return nil, fmt.Errorf("%s already exists", outDir)
	}
	slices.SortStableFunc(found, func(a, b version) int {
		return cmp.Or(cmp.Compare(b.major, a.major), cmp.Compare(b.minor, a.minor))
	})
	versions := make([]string, len(found))
	for i, v := range found {
		versions[i] = v.name
	}

	docsJSONs := map[string]any{}
	for _, v := range versions {
		data, err := os.ReadFile(filepath.Join(versionsDir, v, "docs.json"))
		if err != nil {
			return nil, err
		}
		if docsJSONs[v], err = decodeJSON(data); err != nil {
			return nil, fmt.Errorf("%s/docs.json: %w", v, err)
		}
	}
	site, err := combinedDocsJSON(versions, docsJSONs)
	if err != nil {
		return nil, err
	}

	if err := os.CopyFS(outDir, os.DirFS(filepath.Join(versionsDir, versions[0]))); err != nil {
		return nil, err
	}
	if err := rewriteVersion(outDir, ""); err != nil {
		return nil, err
	}
	for _, v := range versions[1:] {
		target := filepath.Join(outDir, v)
		if err := os.CopyFS(target, os.DirFS(filepath.Join(versionsDir, v))); err != nil {
			return nil, err
		}
		for _, name := range siteFiles {
			if err := os.Remove(filepath.Join(target, name)); err != nil && !errors.Is(err, fs.ErrNotExist) {
				return nil, err
			}
		}
		if err := rewriteVersion(target, v); err != nil {
			return nil, err
		}
	}

	f, err := os.Create(filepath.Join(outDir, "docs.json"))
	if err != nil {
		return nil, err
	}
	enc := json.NewEncoder(f)
	enc.SetEscapeHTML(false)
	enc.SetIndent("", "  ")
	if err := enc.Encode(site); err != nil {
		_ = f.Close()
		return nil, err
	}
	return versions, f.Close()
}

// combinedDocsJSON merges the docs.json of each version, newest first, into
// the docs.json of the site: one navigation per version, and every version's
// OpenAPI spec.
func combinedDocsJSON(versions []string, docsJSONs map[string]any) (object, error) {
	navigations := make([]any, len(versions))
	var site, siteNavigation object
	for i, v := range versions {
		docsJSON, ok := docsJSONs[v].(object)
		if !ok {
			return nil, fmt.Errorf("%s/docs.json is not an object", v)
		}
		value, _ := docsJSON.get("navigation")
		navigation, ok := value.(object)
		if !ok {
			return nil, fmt.Errorf("%s/docs.json has no navigation object", v)
		}
		var tree any = slices.DeleteFunc(slices.Clone(navigation), func(m member) bool { return m.Key == "global" })
		if i > 0 {
			tree = prefixNavigation(tree, v)
		}
		versionNavigation := append(object{{"version", v}}, tree.(object)...)
		if i == 0 {
			site, siteNavigation = docsJSON, navigation
			versionNavigation = append(versionNavigation, member{"tag", "Latest"})
		}
		navigations[i] = versionNavigation
	}

	combinedNavigation := object{{"versions", navigations}}
	if global, ok := siteNavigation.get("global"); ok {
		combinedNavigation = append(combinedNavigation, member{"global", global})
	}
	api := object{}
	if value, ok := site.get("api"); ok {
		if api, ok = value.(object); !ok {
			return nil, fmt.Errorf("%s/docs.json has an api that is not an object", versions[0])
		}
	}
	specs := []any{Spec}
	for _, v := range versions[1:] {
		specs = append(specs, v+"/"+Spec)
	}
	return site.with("navigation", combinedNavigation).with("api", api.with("openapi", specs)), nil
}

// prefixNavigation points every page in a navigation tree at folder. External
// URLs stay as they are.
func prefixNavigation(node any, folder string) any {
	switch n := node.(type) {
	case []any:
		out := make([]any, len(n))
		for i, item := range n {
			out[i] = prefixNavigation(item, folder)
		}
		return out
	case object:
		out := make(object, len(n))
		for i, m := range n {
			pages, isPages := m.Value.([]any)
			if m.Key != "pages" || !isPages {
				out[i] = member{m.Key, prefixNavigation(m.Value, folder)}
				continue
			}
			prefixed := make([]any, len(pages))
			for j, page := range pages {
				if s, ok := page.(string); ok && !strings.Contains(s, "://") {
					prefixed[j] = folder + "/" + s
				} else {
					prefixed[j] = prefixNavigation(page, folder)
				}
			}
			out[i] = member{m.Key, prefixed}
		}
		return out
	}
	return node
}

// rewriteVersion rewrites the pages of the version in root. An empty folder
// means the site root. Links and assets point at the version's copy, and
// openapi frontmatter names the version's spec. A link to a path that the
// version does not have keeps its root destination, so the site redirects
// still apply.
func rewriteVersion(root, folder string) error {
	spec := Spec
	sitePaths := map[string]bool{}
	if folder != "" {
		spec = folder + "/" + Spec
		err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
			if err != nil || !d.Type().IsRegular() {
				return err
			}
			rel, err := filepath.Rel(root, path)
			if err != nil {
				return err
			}
			rel = filepath.ToSlash(rel)
			sitePaths[rel] = true
			for _, suffix := range []string{".mdx", ".md"} {
				if page, ok := strings.CutSuffix(rel, suffix); ok {
					sitePaths[page] = true
					if folderPage, ok := strings.CutSuffix(page, "/index"); ok {
						sitePaths[folderPage] = true
					}
				}
			}
			return nil
		})
		if err != nil {
			return err
		}
	}
	return filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() || !textSuffixes[filepath.Ext(path)] {
			return err
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		text := rootRef.ReplaceAllStringFunc(string(data), func(ref string) string {
			g := rootRef.FindStringSubmatch(ref)
			if sitePaths[strings.TrimRight(g[2], "/")] {
				return g[1] + "/" + folder + "/" + g[2]
			}
			return ref
		})
		text = openAPIFrontmatter.ReplaceAllString(text, "${1}/"+spec+" ${2}${3}")
		if text == string(data) {
			return nil
		}
		return os.WriteFile(path, []byte(text), 0o644)
	})
}
