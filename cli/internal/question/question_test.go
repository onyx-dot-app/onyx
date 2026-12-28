package question

import (
	"reflect"
	"testing"

	"github.com/onyx-dot-app/onyx/cli/internal/models"
)

func TestParse(t *testing.T) {
	q := models.ToolQuestion{ID: "scope", Options: []models.ToolQuestionOption{{Label: "Company"}, {Label: "Team"}}}
	for line, want := range map[string]models.ToolQuestionAnswer{
		"1":        {QuestionID: "scope", OptionLabels: []string{"Company"}},
		" 2\n":     {QuestionID: "scope", OptionLabels: []string{"Team"}},
		"0":        {QuestionID: "scope", UserNote: "0"},
		"3":        {QuestionID: "scope", UserNote: "3"},
		"-1":       {QuestionID: "scope", UserNote: "-1"},
		"":         {QuestionID: "scope", UserNote: NoAnswer},
		"  \n":     {QuestionID: "scope", UserNote: NoAnswer},
		"EU only":  {QuestionID: "scope", UserNote: "EU only"},
		"2 people": {QuestionID: "scope", UserNote: "2 people"},
	} {
		if got := Parse(q, line, false); !reflect.DeepEqual(got, want) {
			t.Errorf("Parse(%q) = %+v, want %+v", line, got, want)
		}
	}
}

func TestAnsweredListsEveryChosenOption(t *testing.T) {
	req := models.ToolQuestionRequestEvent{Questions: []models.ToolQuestion{{ID: "channels", Header: "Channels"}, {ID: "scope", Header: "Scope"}}}
	answers := []models.ToolQuestionAnswer{
		{QuestionID: "channels", OptionLabels: []string{"Email", "Wiki"}, UserNote: "Teams"},
		{QuestionID: "scope", UserNote: "EU"},
	}
	if got, want := Answered(req, answers), "Channels: Email, Wiki, Teams; Scope: EU"; got != want {
		t.Errorf("Answered = %q, want %q", got, want)
	}
}

func TestParseChoosesSeveralOptionsOnlyForAMultiSelectQuestion(t *testing.T) {
	options := []models.ToolQuestionOption{{Label: "bug"}, {Label: "ui"}, {Label: "docs"}}
	multi := models.ToolQuestion{ID: "labels", MultiSelect: true, Options: options}
	single := models.ToolQuestion{ID: "labels", Options: options}
	for _, tc := range []struct {
		q    models.ToolQuestion
		line string
		want models.ToolQuestionAnswer
	}{
		{multi, "1,3", models.ToolQuestionAnswer{QuestionID: "labels", OptionLabels: []string{"bug", "docs"}}},
		{multi, " 3 1 3 ", models.ToolQuestionAnswer{QuestionID: "labels", OptionLabels: []string{"docs", "bug"}}},
		{multi, "1, 4", models.ToolQuestionAnswer{QuestionID: "labels", UserNote: "1, 4"}},
		{single, "1,3", models.ToolQuestionAnswer{QuestionID: "labels", UserNote: "1,3"}},
		{single, "2", models.ToolQuestionAnswer{QuestionID: "labels", OptionLabels: []string{"ui"}}},
	} {
		if got := Parse(tc.q, tc.line, false); !reflect.DeepEqual(got, tc.want) {
			t.Errorf("Parse(multi=%v, %q) = %+v, want %+v", tc.q.MultiSelect, tc.line, got, tc.want)
		}
	}
}

func TestParseInAFormTakesNoNote(t *testing.T) {
	choice := models.ToolQuestion{ID: "approval_choice", Options: []models.ToolQuestionOption{{Label: "Allow once"}, {Label: "Deny"}}}
	field := models.ToolQuestion{ID: "note", Input: &models.ToolQuestionInput{Type: "string"}}
	for _, tc := range []struct {
		q    models.ToolQuestion
		line string
		want models.ToolQuestionAnswer
	}{
		{choice, "1", models.ToolQuestionAnswer{QuestionID: "approval_choice", OptionLabels: []string{"Allow once"}}},
		{choice, "please", models.ToolQuestionAnswer{QuestionID: "approval_choice"}},
		{field, " Thanks ", models.ToolQuestionAnswer{QuestionID: "note", Value: " Thanks "}},
		{field, "  ", models.ToolQuestionAnswer{QuestionID: "note"}},
		{field, "", models.ToolQuestionAnswer{QuestionID: "note"}},
	} {
		if got := Parse(tc.q, tc.line, true); !reflect.DeepEqual(got, tc.want) {
			t.Errorf("Parse(%s, %q) = %+v, want %+v", tc.q.ID, tc.line, got, tc.want)
		}
	}
}

func TestADeclinedFormShowsAsDeclined(t *testing.T) {
	req := models.ToolQuestionRequestEvent{Questions: []models.ToolQuestion{{ID: "approval_choice", Header: "Approval"}}}
	if got := Outcome(req, models.ToolQuestionResolvedEvent{Outcome: models.QuestionOutcomeDeclined}); got != "Declined: Approval" {
		t.Fatalf("Outcome = %q", got)
	}
}

func TestParseLeavesAnOptionalFormQuestionEmptyAtTheSkipToken(t *testing.T) {
	field := models.ToolQuestion{ID: "note", Optional: true, Defaults: []string{"Thanks"}, Input: &models.ToolQuestionInput{Type: "string"}}
	if got, want := Parse(field, " - ", true), (models.ToolQuestionAnswer{QuestionID: "note"}); !reflect.DeepEqual(got, want) {
		t.Errorf("Parse(optional, %q) = %+v, want %+v", "-", got, want)
	}
	field.Optional = false
	if got, want := Parse(field, "-", true), (models.ToolQuestionAnswer{QuestionID: "note", Value: "-"}); !reflect.DeepEqual(got, want) {
		t.Errorf("Parse(required, %q) = %+v, want %+v", "-", got, want)
	}
	field.Optional, field.Defaults = true, nil
	if got, want := Parse(field, "-", true), (models.ToolQuestionAnswer{QuestionID: "note", Value: "-"}); !reflect.DeepEqual(got, want) {
		t.Errorf("Parse(optional with no default, %q) = %+v, want %+v", "-", got, want)
	}
}
