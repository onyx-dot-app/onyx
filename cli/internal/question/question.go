// Package question formats the agent's questions and their answers for the
// terminal. Question fields come from the model, so every value passes
// through sanitize.
package question

import (
	"slices"
	"strconv"
	"strings"
	"unicode"

	"github.com/onyx-dot-app/onyx/cli/internal/models"
	"github.com/onyx-dot-app/onyx/cli/internal/sanitize"
)

// NoAnswer is the note that answers a question when no one can answer it here.
const NoAnswer = "No answer. Continue with your best judgment."

// Skip is the line that leaves a form's optional question empty, also when it
// has defaults.
const Skip = "-"

// Title names a question request by the headers of its questions.
func Title(req models.ToolQuestionRequestEvent) string {
	var headers []string
	for _, q := range req.Questions {
		if header := sanitize.Line(q.Header); header != "" {
			headers = append(headers, header)
		}
	}
	if len(headers) == 0 {
		return "Question"
	}
	return strings.Join(headers, ", ")
}

// Option is the line of a choice of q: its label, what it means, and whether
// q starts with it.
func Option(q models.ToolQuestion, option models.ToolQuestionOption) string {
	line := sanitize.Line(option.Label)
	if description := sanitize.Line(option.Description); description != "" {
		line += ": " + description
	}
	if slices.Contains(q.Defaults, option.Label) {
		line += " (default)"
	}
	return line
}

// Start is the row of the option that q starts on: its first default
// option, or the first. While the user keeps it, an empty answer keeps all of
// q's defaults (Parse).
func Start(q models.ToolQuestion) int {
	for i, option := range q.Options {
		if slices.Contains(q.Defaults, option.Label) {
			return i
		}
	}
	return 0
}

// Kept is the text of the defaults that an empty answer to q keeps.
func Kept(q models.ToolQuestion) string {
	return sanitize.Line(strings.Join(q.Defaults, ", "))
}

// Parse reads a line typed at a prompt as the answer to q: the number of an
// option chooses it, numbers such as "1,3" or "1 3" choose several options
// of a multi-select question, other text is a note, and an empty line keeps
// the question's defaults or is NoAnswer. In an MCP server's form (form), a
// field takes the line as typed as its Value, and a question has no note, so other
// text and an empty line with no defaults leave it empty. Skip leaves an
// optional question of a form with defaults empty; elsewhere it is a value.
func Parse(q models.ToolQuestion, line string, form bool) models.ToolQuestionAnswer {
	text := strings.TrimSpace(line)
	answer := models.ToolQuestionAnswer{QuestionID: q.ID}
	switch {
	case form && q.Optional && len(q.Defaults) > 0 && text == Skip:
		return answer
	case text == "" && len(q.Defaults) > 0 && q.Input != nil:
		answer.Value = q.Defaults[0]
		return answer
	case text == "" && len(q.Defaults) > 0:
		answer.OptionLabels = q.Defaults
		return answer
	case q.Input != nil:
		if text != "" {
			answer.Value = line
		}
		return answer
	}
	numbers := strings.FieldsFunc(text, func(r rune) bool { return r == ',' || unicode.IsSpace(r) })
	if len(numbers) == 1 || (q.MultiSelect && len(numbers) > 1) {
		var labels []string
		for _, number := range numbers {
			n, err := strconv.Atoi(number)
			if err != nil || n < 1 || n > len(q.Options) {
				labels = nil
				break
			}
			if label := q.Options[n-1].Label; !slices.Contains(labels, label) {
				labels = append(labels, label)
			}
		}
		if labels != nil {
			answer.OptionLabels = labels
			return answer
		}
	}
	if form {
		return answer
	}
	if text == "" {
		text = NoAnswer
	}
	answer.UserNote = text
	return answer
}

// Expected describes the text that a typed form field takes, after "type".
// The value goes to the server as typed, so a date or date-time field shows
// the format that the server expects.
func Expected(input models.ToolQuestionInput) string {
	switch input.Format {
	case "date":
		return "a date as YYYY-MM-DD, such as 2026-12-10"
	case "date-time":
		return "a date and time in RFC 3339 with an offset, such as 2026-12-10T15:00:00-08:00"
	}
	return "the value"
}

// Asker names who asks the request: the MCP server of a form, or the agent.
func Asker(req models.ToolQuestionRequestEvent) string {
	if req.Elicitation != nil {
		return sanitize.Line(req.Elicitation.ServerName) + " asks for your input"
	}
	return ""
}

// Unanswered answers every question of req with NoAnswer.
func Unanswered(req models.ToolQuestionRequestEvent) []models.ToolQuestionAnswer {
	answers := make([]models.ToolQuestionAnswer, len(req.Questions))
	for i, q := range req.Questions {
		answers[i] = models.ToolQuestionAnswer{QuestionID: q.ID, UserNote: NoAnswer}
	}
	return answers
}

// Answered describes card answers as "Header: answer", one for each question
// of req, in its order.
func Answered(req models.ToolQuestionRequestEvent, answers []models.ToolQuestionAnswer) string {
	byID := make(map[string]models.ToolQuestionAnswer, len(answers))
	for _, answer := range answers {
		byID[answer.QuestionID] = answer
	}
	var parts []string
	for _, q := range req.Questions {
		answer, ok := byID[q.ID]
		if !ok {
			continue
		}
		var text []string
		for _, value := range append(append([]string{}, answer.OptionLabels...), answer.UserNote, answer.Value) {
			if value = sanitize.Line(value); value != "" {
				text = append(text, value)
			}
		}
		parts = append(parts, sanitize.Line(q.Header)+": "+strings.Join(text, ", "))
	}
	return strings.Join(parts, "; ")
}

// Outcome describes how a question request ended.
func Outcome(req models.ToolQuestionRequestEvent, resolved models.ToolQuestionResolvedEvent) string {
	switch {
	case resolved.Outcome == models.QuestionOutcomeDeclined:
		return "Declined: " + Title(req)
	case resolved.Outcome != models.QuestionOutcomeAnswered:
		return "Not answered: " + Title(req)
	case resolved.AnsweredVia == models.QuestionAnsweredViaMessage:
		return "Answered in the chat: " + Title(req)
	default:
		if answered := Answered(req, resolved.Answers); answered != "" {
			return "Answered: " + answered
		}
		return "Answered: " + Title(req)
	}
}
