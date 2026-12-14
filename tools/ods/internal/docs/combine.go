// Package docs builds the Mintlify documentation site in documentation/.
package docs

import (
	"cmp"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

// Spec is the path of the public OpenAPI spec inside one version of the docs.
const Spec = "developers/api_reference/openapi.json"

// pySpace is the class of characters that Python's \s matches. Go's \s matches
// ASCII whitespace only.
const pySpace = `\t\n\v\f\r\x1c-\x1f \x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}`

var (
	versionDir = regexp.MustCompile(`^v([0-9]+)\.([0-9]+)$`)
	// A root-relative link or asset path right after a quote or an opening
	// parenthesis. A path that starts with "//" names another host.
	rootRef            = regexp.MustCompile(`(["'(])/([^` + pySpace + `"')#?]+)`)
	openAPIFrontmatter = regexp.MustCompile(`(?m)^(openapi:[` + pySpace + `]*["']?)(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)([` + pySpace + `])`)
	textSuffixes       = map[string]bool{".mdx": true, ".md": true, ".jsx": true, ".tsx": true, ".js": true, ".css": true}
	// Mintlify loads every docs.json and .css file in the tree, so an archived
	// copy keeps neither.
	siteFiles = []string{"docs.json", "style.css"}
	// Python reads text with universal newlines.
	universalNewlines = strings.NewReplacer("\r\n", "\n", "\r", "\n")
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

	var b strings.Builder
	encodeJSON(&b, site, "")
	b.WriteString("\n")
	return versions, os.WriteFile(filepath.Join(outDir, "docs.json"), []byte(b.String()), 0o644)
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
		versionNavigation := object{{"version", v}}
		for _, m := range tree.(object) {
			versionNavigation = versionNavigation.with(m.Key, m.Value)
		}
		if i == 0 {
			site, siteNavigation = docsJSON, navigation
			versionNavigation = versionNavigation.with("tag", "Latest")
		}
		navigations[i] = versionNavigation
	}

	combinedNavigation := object{{"versions", navigations}}
	if global, ok := siteNavigation.get("global"); ok {
		combinedNavigation = combinedNavigation.with("global", global)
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
// means the site root.
func rewriteVersion(root, folder string) error {
	spec := Spec
	sitePaths := map[string]bool{}
	if folder != "" {
		spec = folder + "/" + Spec
		var err error
		if sitePaths, err = pathsIn(root); err != nil {
			return err
		}
	}
	return filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() {
			return err
		}
		if i := strings.LastIndex(d.Name(), "."); i <= 0 || !textSuffixes[d.Name()[i:]] {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if !utf8.Valid(data) {
			return fmt.Errorf("%s is not UTF-8", path)
		}
		text := universalNewlines.Replace(string(data))
		newText := rewritePage(text, folder, spec, sitePaths)
		if newText == text {
			return nil
		}
		return os.WriteFile(path, []byte(newText), 0o644)
	})
}

// pathsIn returns every path a root-relative link can name in the tree at
// root: files, pages without their suffix, and folders that have an index page.
func pathsIn(root string) (map[string]bool, error) {
	paths := map[string]bool{}
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || !d.Type().IsRegular() {
			return err
		}
		rel, err := filepath.Rel(root, path)
		if err != nil {
			return err
		}
		rel = filepath.ToSlash(rel)
		paths[rel] = true
		for _, suffix := range []string{".mdx", ".md"} {
			if page, ok := strings.CutSuffix(rel, suffix); ok {
				paths[page] = true
				if folderPage, ok := strings.CutSuffix(page, "/index"); ok {
					paths[folderPage] = true
				}
			}
		}
		return nil
	})
	return paths, err
}

// rewritePage points the links and assets of a page at the version in folder
// and names the version's spec in openapi frontmatter. A link to a path that
// the version does not have keeps its root destination, so the site redirects
// still apply.
func rewritePage(text, folder, spec string, sitePaths map[string]bool) string {
	text = replaceSubmatches(rootRef, text, func(g []string) string {
		if sitePaths[strings.TrimRight(g[2], "/")] {
			return g[1] + "/" + folder + "/" + g[2]
		}
		return g[0]
	})
	return replaceSubmatches(openAPIFrontmatter, text, func(g []string) string {
		return g[1] + "/" + spec + " " + g[2] + g[3]
	})
}

func replaceSubmatches(re *regexp.Regexp, text string, replace func(groups []string) string) string {
	var b strings.Builder
	last := 0
	for _, loc := range re.FindAllStringSubmatchIndex(text, -1) {
		groups := make([]string, len(loc)/2)
		for i := range groups {
			groups[i] = text[loc[2*i]:loc[2*i+1]]
		}
		b.WriteString(text[last:loc[0]])
		b.WriteString(replace(groups))
		last = loc[1]
	}
	b.WriteString(text[last:])
	return b.String()
}
