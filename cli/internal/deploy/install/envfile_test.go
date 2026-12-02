package install

import (
	"strings"
	"testing"
)

func TestSetVarReplacesAllUncommentedLines(t *testing.T) {
	in := "IMAGE_TAG=latest\nOTHER=1\nIMAGE_TAG=stale\n"
	out := SetVar(in, "IMAGE_TAG", "v1.2.3")
	if strings.Count(out, "IMAGE_TAG=v1.2.3") != 2 || strings.Contains(out, "latest") {
		t.Fatalf("got %q", out)
	}
}

func TestSetVarAppendsWhenMissing(t *testing.T) {
	out := SetVar("OTHER=1", "IMAGE_TAG", "edge")
	if !strings.HasSuffix(out, "OTHER=1\nIMAGE_TAG=edge\n") {
		t.Fatalf("got %q", out)
	}
}

func TestSetVarDoesNotTouchCommentedLines(t *testing.T) {
	in := "# IMAGE_TAG=old\nIMAGE_TAG=latest\n"
	out := SetVar(in, "IMAGE_TAG", "v1")
	if !strings.Contains(out, "# IMAGE_TAG=old") {
		t.Fatalf("commented line was modified: %q", out)
	}
	if !strings.Contains(out, "IMAGE_TAG=v1\n") {
		t.Fatalf("uncommented line not set: %q", out)
	}
}

func TestSetVarUncommentUncommentsAndSets(t *testing.T) {
	in := "# SOME_FLAG=false\nOTHER=1\n"
	out := SetVarUncomment(in, "SOME_FLAG", "true")
	if !strings.Contains(out, "SOME_FLAG=true") || strings.Contains(out, "# SOME_FLAG") {
		t.Fatalf("got %q", out)
	}

	// Appends when no line matches at all.
	out = SetVarUncomment("OTHER=1\n", "SANDBOX_BACKEND", "docker")
	if !strings.HasSuffix(out, "SANDBOX_BACKEND=docker\n") {
		t.Fatalf("got %q", out)
	}
}

func TestVarStripsQuotesAndSpace(t *testing.T) {
	content := `USER_AUTH_SECRET="abc 123"` + "\nIMAGE_TAG=v1.0.0 \n# IMAGE_TAG=commented\n"
	if got := Var(content, "USER_AUTH_SECRET"); got != "abc123" {
		t.Fatalf("got %q", got)
	}
	if got := Var(content, "IMAGE_TAG"); got != "v1.0.0" {
		t.Fatalf("got %q", got)
	}
	if got := Var(content, "MISSING"); got != "" {
		t.Fatalf("got %q", got)
	}
}

func TestUnsetVarKeepsCommentedLines(t *testing.T) {
	in := "ENABLE_CRAFT=true\n# ENABLE_CRAFT=false\nOTHER=1\nENABLE_CRAFT=x\n"
	if got, want := UnsetVar(in, "ENABLE_CRAFT"), "# ENABLE_CRAFT=false\nOTHER=1\n"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}

// COMPOSE_PROFILES is shared: the CLI owns the s3-filestore entry, the user
// owns the rest, so mode switches edit one entry rather than the value.
func TestProfileListEditsOneEntry(t *testing.T) {
	cases := []struct{ list, without, with string }{
		{"s3-filestore", "", "s3-filestore"},
		{"s3-filestore,monitoring", "monitoring", "s3-filestore,monitoring"},
		{"monitoring,s3-filestore,gpu", "monitoring,gpu", "monitoring,s3-filestore,gpu"},
		{"monitoring", "monitoring", "monitoring,s3-filestore"},
		{"", "", "s3-filestore"},
		// Hand-written values are not always tidy.
		{" monitoring , s3-filestore ", "monitoring", " monitoring , s3-filestore "},
		{"monitoring,,gpu", "monitoring,gpu", "monitoring,gpu,s3-filestore"},
	}
	for _, tc := range cases {
		if got := withoutProfile(tc.list, s3FilestoreProfile); got != tc.without {
			t.Errorf("withoutProfile(%q) = %q, want %q", tc.list, got, tc.without)
		}
		if got := withProfile(tc.list, s3FilestoreProfile); got != tc.with {
			t.Errorf("withProfile(%q) = %q, want %q", tc.list, got, tc.with)
		}
		if hasProfile(tc.without, s3FilestoreProfile) {
			t.Errorf("withoutProfile(%q) still activates %s", tc.list, s3FilestoreProfile)
		}
		if !hasProfile(tc.with, s3FilestoreProfile) {
			t.Errorf("withProfile(%q) does not activate %s", tc.list, s3FilestoreProfile)
		}
	}
}
