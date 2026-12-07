package install

import (
	"slices"
	"strings"
)

// SetVar sets KEY=value, replacing all `^KEY=` lines or appending.
func SetVar(content, key, value string) string {
	return setVar(content, key, value, false)
}

// SetVarUncomment sets KEY=value, also replacing commented `^#* *KEY=` lines.
func SetVarUncomment(content, key, value string) string {
	return setVar(content, key, value, true)
}

func setVar(content, key, value string, matchCommented bool) string {
	lines := strings.Split(content, "\n")
	replaced := false
	for i, line := range lines {
		if matchesKey(line, key, matchCommented) {
			lines[i] = key + "=" + value
			replaced = true
		}
	}
	if replaced {
		return strings.Join(lines, "\n")
	}
	if !strings.HasSuffix(content, "\n") && content != "" {
		content += "\n"
	}
	return content + key + "=" + value + "\n"
}

// Var returns the value of the first `KEY=` line ("" if absent), with spaces
// and quotes stripped (install.sh: cut -d= -f2 | tr -d ' "\” ).
func Var(content, key string) string {
	for _, line := range strings.Split(content, "\n") {
		if rest, ok := strings.CutPrefix(line, key+"="); ok {
			return strings.NewReplacer(" ", "", `"`, "", "'", "").Replace(rest)
		}
	}
	return ""
}

func hasProfile(list, profile string) bool {
	return slices.Contains(profileList(list), profile)
}

func withoutProfile(list, profile string) string {
	kept := slices.DeleteFunc(profileList(list), func(p string) bool { return p == profile })
	return strings.Join(kept, ",")
}

func withProfile(list, profile string) string {
	if hasProfile(list, profile) {
		return list
	}
	return strings.Join(append(profileList(list), profile), ",")
}

func profileList(list string) []string {
	var out []string
	for _, p := range strings.Split(list, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}

func matchesKey(line, key string, matchCommented bool) bool {
	if strings.HasPrefix(line, key+"=") {
		return true
	}
	if !matchCommented {
		return false
	}
	rest := strings.TrimLeft(line, "#")
	rest = strings.TrimLeft(rest, " ")
	return rest != line && strings.HasPrefix(rest, key+"=")
}

// UnsetVar deletes every uncommented `KEY=` line.
func UnsetVar(content, key string) string {
	lines := strings.Split(content, "\n")
	kept := slices.DeleteFunc(lines, func(line string) bool { return matchesKey(line, key, false) })
	return strings.Join(kept, "\n")
}
