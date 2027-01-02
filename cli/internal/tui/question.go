package tui

import (
	"context"
	"maps"
	"slices"
	"strconv"
	"strings"
	"time"

	tea "charm.land/bubbletea/v2"
	"charm.land/lipgloss/v2"
	"github.com/charmbracelet/x/ansi"

	"github.com/onyx-dot-app/onyx/cli/internal/api"
	"github.com/onyx-dot-app/onyx/cli/internal/approval"
	"github.com/onyx-dot-app/onyx/cli/internal/models"
	"github.com/onyx-dot-app/onyx/cli/internal/question"
	"github.com/onyx-dot-app/onyx/cli/internal/sanitize"
)

type questionCard struct {
	request    models.ToolQuestionRequestEvent
	responseID int
	step       int
	// selected is the row of the step: an option, or Other after them.
	// Until the user moves (moved), the step is on question.Start, and Enter
	// keeps the question's defaults.
	selected int
	moved    bool
	noting   bool
	// answers holds the answers to the questions before step.
	answers []models.ToolQuestionAnswer
	// draft is the typed answer of this card while another card takes the
	// input.
	draft   string
	sending bool
	// decided describes the outcome of this client's answer, and message is
	// the text that it typed. The card shows them until the server's
	// resolution or a session load replaces them.
	decided string
	message string
}

type questionsAnsweredMsg struct {
	sessionID  string
	responseID int
	agent      bool
	streams    int
	requestID  string
	answers    models.QuestionAnswers
	result     models.QuestionAnswersResult
	err        error
}

// renderQuestionCard renders a question request. Only the active card takes
// input. stoppable offers Stop for the running response that waits.
func renderQuestionCard(card questionCard, active, stoppable bool, width int) string {
	if card.decided != "" {
		return questionRecord(card.decided, card.message)
	}
	questions := card.request.Questions
	if len(questions) == 0 {
		return questionRecord("Question: "+question.Title(card.request), "")
	}
	step := min(card.step, len(questions)-1)
	current := questions[step]
	form := card.request.Elicitation != nil
	// A form field shows its title, and its description only when it says
	// more.
	heading, body := current.Header, current.Question
	if form {
		heading, body = current.Question, ""
		if current.Description != nil {
			body = *current.Description
		}
	}
	title := "● Question: " + sanitize.Line(heading)
	if len(questions) > 1 {
		title = "● Question " + strconv.Itoa(step+1) + " of " + strconv.Itoa(len(questions)) + ": " + sanitize.Line(heading)
	}
	var lines []string
	addText := func(text string) {
		for _, row := range strings.Split(ansi.Wrap(sanitize.Line(text), max(width-5, 16), ""), "\n") {
			lines = append(lines, "    "+row)
		}
	}
	if form {
		lines = append(lines, warnStyle.Render("● "+question.Asker(card.request)))
		addText(card.request.Elicitation.Message)
	}
	lines = append(lines, warnStyle.Render(title))
	if agent := approval.AgentRequest(card.request.AgentName, "your answer"); agent != "" {
		lines = append(lines, dimInfoStyle.Render("    "+agent))
	}
	if answered := question.Answered(card.request, card.answers); answered != "" {
		lines = append(lines, dimInfoStyle.Render("    "+answered))
	}
	if body != "" {
		addText(body)
	}
	if form && current.Input != nil {
		addText("Type " + question.Expected(*current.Input))
	}
	rows := make([]string, 0, len(current.Options)+1)
	for i, option := range current.Options {
		rows = append(rows, strconv.Itoa(i+1)+". "+question.Option(current, option))
	}
	// In a form, Decline is never the first row of a typed field, so Enter
	// with no value does not decline the form.
	switch {
	case !form:
		rows = append(rows, "Other: type your own answer")
	case current.Input != nil && card.request.AgentName != "" && len(current.Defaults) > 0:
		// A background agent's field takes text only after enter, so typed
		// text stays the next chat message.
		rows = append(rows, "Value: press enter to type it (default: "+question.Kept(current)+")")
	case current.Input != nil && card.request.AgentName != "":
		rows = append(rows, "Value: press enter to type it")
	case current.Input != nil && len(current.Defaults) > 0:
		rows = append(rows, "Value: enter keeps "+question.Kept(current)+", or type another")
	case current.Input != nil:
		rows = append(rows, "Value: type it and press enter")
	}
	if form && current.Optional {
		rows = append(rows, "Skip")
	}
	if form {
		rows = append(rows, "Decline")
	}
	// Choices wrap under their text, so no part of a choice is hidden.
	rowLines := func(row string) []string {
		// A continuation row has a 7-column indent and keeps a 1-column margin.
		return strings.Split(ansi.Wrap(row, max(width-8, 14), ""), "\n")
	}
	switch {
	case !active:
		for _, row := range rows[:len(rows)-1] {
			for j, line := range rowLines(row) {
				if j == 0 {
					lines = append(lines, "    "+line)
				} else {
					lines = append(lines, "       "+line)
				}
			}
		}
		lines = append(lines, dimInfoStyle.Render("    Waits for the request above."))
	case card.sending:
		lines = append(lines, dimInfoStyle.Render("    Sending your answer…"))
	case card.noting && form:
		lines = append(lines, "  "+lipgloss.NewStyle().Foreground(accentColor).Bold(true).Render("> Value"))
		hint := "    Type the value and press enter • esc back"
		if len(current.Defaults) > 0 {
			hint = "    Type the value, or press enter to keep " + question.Kept(current) + " • esc back"
		}
		lines = append(lines, dimInfoStyle.Render(hint))
	case card.noting:
		lines = append(lines, "  "+lipgloss.NewStyle().Foreground(accentColor).Bold(true).Render("> Other"))
		lines = append(lines, dimInfoStyle.Render("    Type your answer and press enter • esc back"))
	default:
		at := card.selected
		if !card.moved {
			at = question.Start(current)
		}
		selected := lipgloss.NewStyle().Foreground(accentColor).Bold(true)
		for i, row := range rows {
			for j, line := range rowLines(row) {
				switch {
				case i == at && j == 0:
					lines = append(lines, "  "+selected.Render("> "+line))
				case i == at:
					lines = append(lines, "  "+selected.Render("     "+line))
				case j == 0:
					lines = append(lines, "    "+line)
				default:
					lines = append(lines, "       "+line)
				}
			}
		}
		confirm := "enter confirm"
		if !card.moved && current.Input == nil && len(current.Defaults) > 0 {
			confirm = "enter keeps " + question.Kept(current)
		}
		reply := " • or type a reply"
		if card.request.AgentName != "" {
			reply = ""
		}
		hint := "    ↑↓ or a number • " + confirm + reply
		switch {
		case form && current.Input != nil:
			hint = "    ↑↓ choose • enter confirm"
		case current.MultiSelect:
			hint = "    ↑↓ or numbers such as 1,3 • " + confirm + reply
		}
		if stoppable {
			hint += " • esc stop the response"
		}
		lines = append(lines, dimInfoStyle.Render(hint))
	}
	for i := range lines {
		lines[i] = ansi.Truncate(lines[i], max(width-1, 20), "…")
	}
	return strings.Join(lines, "\n")
}

// lastRow is the index of the last row of a question: Other, or Decline in
// an MCP server's form, after the options or a typed field's Value, and an
// optional field's Skip.
func lastRow(req models.ToolQuestionRequestEvent, q models.ToolQuestion) int {
	row := len(q.Options)
	if req.Elicitation != nil && q.Input != nil {
		row++
	}
	if req.Elicitation != nil && q.Optional {
		row++
	}
	return row
}

func questionRecord(outcome, message string) string {
	record := infoStyle.Render("● " + outcome)
	if message != "" {
		record += "\n" + userPrefixStyle.Render("❯ ") + sanitize.Terminal(message)
	}
	return record
}

func (m Model) questionIndex(questionRequestID string) int {
	for i, card := range m.questions {
		if card.request.QuestionRequestID == questionRequestID {
			return i
		}
	}
	return -1
}

// activeQuestion is the index of the oldest card that waits for this
// client's answer, or -1. The chat's own questions come before a background
// agent's. An undecided approval request of the chat's own agent for the
// same response takes input first; a background agent's request does not.
func (m Model) activeQuestion() int {
	for _, own := range []bool{true, false} {
		for i, card := range m.questions {
			if card.decided != "" || (card.request.AgentName == "") != own {
				continue
			}
			for _, request := range m.approvals {
				if request.decided == "" && request.request.AgentName == "" &&
					(request.responseID == card.responseID || request.responseID == 0 || card.responseID == 0) {
					return -1
				}
			}
			return i
		}
	}
	return -1
}

func (m Model) renderQuestions() {
	active := m.activeQuestion()
	running := m.isStreaming && !m.awaitingUser
	for i, card := range m.questions {
		m.viewport.setCard(card.request.QuestionRequestID, renderQuestionCard(card, i == active, running, m.viewport.width))
	}
}

func (m Model) resolveQuestion(index int, outcome, message string) Model {
	id := m.questions[index].request.QuestionRequestID
	resolved := maps.Clone(m.resolvedRequests)
	if resolved == nil {
		resolved = map[string]bool{}
	}
	resolved[id] = true
	m.resolvedRequests = resolved
	m.viewport.setCard(id, questionRecord(outcome, message))
	// The card's typed answer goes with the card, so that no later card
	// takes it.
	if m.draftCard == id {
		m.input.textInput.SetValue("")
		m.draftCard = ""
	}
	m.questions = append(m.questions[:index:index], m.questions[index+1:]...)
	m = m.syncQuestionDraft()
	m.renderCards()
	return m
}

// answerStep records the answer to the active card's current question, and
// sends the card's answers after its last question.
func (m Model) answerStep(index int, answer models.ToolQuestionAnswer) (Model, tea.Cmd) {
	card := &m.questions[index]
	card.answers = append(card.answers[:card.step:card.step], answer)
	card.step++
	card.moved, card.noting, card.draft = false, false, ""
	if card.step < len(card.request.Questions) {
		m.renderCards()
		return m, nil
	}
	return m.sendAnswers(index, models.QuestionAnswers{Answers: card.answers})
}

// sendAnswers sends the answers of a card. A message goes to the card's
// request, and the reply names every card that the message answered.
func (m Model) sendAnswers(index int, answers models.QuestionAnswers) (Model, tea.Cmd) {
	m.questions[index].sending = true
	m.renderCards()
	client, id, responseID, streams := m.client, m.questions[index].request.QuestionRequestID, m.questions[index].responseID, m.streams
	agent := m.questions[index].request.AgentName != ""
	sessionID := ""
	if m.chatSessionID != nil {
		sessionID = *m.chatSessionID
	}
	return m, func() tea.Msg {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		defer cancel()
		result, err := client.AnswerQuestions(ctx, id, answers)
		return questionsAnsweredMsg{sessionID: sessionID, responseID: responseID, agent: agent, streams: streams, requestID: id, answers: answers, result: result, err: err}
	}
}

// takesOwnAnswer reports whether the active question takes typed text as its
// answer: after Other, or at a typed field of an MCP server's form. The draft
// is then the answer as typed, also when it starts with a slash, so no
// command menu opens and no approval shortcut applies.
func (m Model) takesOwnAnswer() bool {
	index := m.activeQuestion()
	if index < 0 {
		return false
	}
	card := m.questions[index]
	return card.noting || (card.request.AgentName == "" && card.step < len(card.request.Questions) && card.request.Questions[card.step].Input != nil)
}

// syncQuestionDraft keeps a typed answer with the card it was typed for.
// When another card takes the input, the text waits on its card, and it
// returns when that card takes the input again.
func (m Model) syncQuestionDraft() Model {
	index := m.activeQuestion()
	activeID := ""
	if m.takesOwnAnswer() {
		activeID = m.questions[index].request.QuestionRequestID
	}
	if activeID == m.draftCard {
		return m
	}
	if owner := m.questionIndex(m.draftCard); owner >= 0 {
		m.questions[owner].draft = m.input.textInput.Value()
		m.input.textInput.SetValue("")
	}
	m.draftCard = activeID
	if activeID != "" && m.questions[index].draft != "" && m.input.textInput.Value() == "" {
		m.input.textInput.SetValue(m.questions[index].draft)
		m.questions[index].draft = ""
	}
	return m
}

func (m Model) handleQuestionsAnswered(msg questionsAnsweredMsg) (tea.Model, tea.Cmd) {
	noLongerWaiting := api.IsNoLongerWaiting(msg.err)
	// Only the card that sent the reply, and the cards that its message
	// answered, change; a reply whose cards are gone, for example after the
	// user opened another chat, shows nothing.
	matched := false
	for i := range m.questions {
		card := &m.questions[i]
		answeredInChat := msg.err == nil && msg.answers.Message != "" && slices.Contains(msg.result.AnsweredQuestionRequestIDs, card.request.QuestionRequestID)
		if !answeredInChat && (!card.sending || card.request.QuestionRequestID != msg.requestID) {
			continue
		}
		matched = true
		card.sending = false
		switch {
		case msg.err == nil && msg.answers.Decline:
			card.decided = "Declined: " + question.Title(card.request)
		case answeredInChat:
			card.decided = "Answered in the chat: " + question.Title(card.request)
			card.message = msg.answers.Message
		case msg.err == nil && msg.answers.Message != "":
			// The server did not answer the card with the message; it waits.
		case msg.err == nil:
			card.decided = "Answered: " + question.Answered(card.request, msg.answers.Answers)
		case noLongerWaiting:
			card.decided = approval.NoLongerWaiting + ": " + question.Title(card.request)
		default:
			// The user answers the card again from its first question.
			card.step, card.moved, card.noting, card.answers = 0, false, false, nil
		}
	}
	switch {
	case !matched:
	case api.IsApprovalPending(msg.err):
		m.viewport.addWarning("Approve or reject the tool call first. Your reply is kept.")
	case msg.err != nil && !noLongerWaiting:
		m.viewport.addError("Could not send the answer: " + msg.err.Error())
	}
	if matched && msg.err != nil && !noLongerWaiting && msg.answers.Message != "" && m.input.textInput.Value() == "" {
		m.input.textInput.SetValue(msg.answers.Message)
	}
	m.renderCards()
	return m.continueAfterAnswer(msg.sessionID, msg.responseID, msg.streams, msg.agent, msg.result.Continuation, msg.err)
}

// handleQuestionKey applies a key to the active card. Enter with a draft
// that is an option's number chooses the option. Other drafts are the
// answer to the current question after Other, and otherwise the reply to
// the response's questions. Slash commands keep working, except after
// Other, where the draft is the answer as typed.
func (m Model) handleQuestionKey(msg tea.KeyPressMsg) (Model, tea.Cmd, bool) {
	index := m.activeQuestion()
	if index < 0 {
		return m, nil, false
	}
	card := &m.questions[index]
	if card.sending {
		// A repeated or held confirm while the answer is sent must not
		// reach a background agent's approval card.
		switch msg.String() {
		case "enter", "up", "down":
			return m, nil, true
		}
		return m, nil, false
	}
	if len(card.request.Questions) == 0 {
		return m, nil, false
	}
	current := card.request.Questions[card.step]
	draft := strings.TrimSpace(m.input.textInput.Value())
	selected := card.selected
	if !card.moved {
		selected = question.Start(current)
	}
	switch msg.String() {
	case "up", "down":
		if card.noting {
			return m, nil, false
		}
		card.selected, card.moved = selected, true
		if msg.String() == "up" && card.selected > 0 {
			card.selected--
		}
		if msg.String() == "down" && card.selected < lastRow(card.request, current) {
			card.selected++
		}
		m.renderCards()
		return m, nil, true
	case "esc":
		if !card.noting {
			return m, nil, false
		}
		card.noting = false
		m.renderCards()
		return m, nil, true
	case "enter":
		if strings.HasPrefix(draft, "/") && !m.takesOwnAnswer() {
			return m, nil, false
		}
		form := card.request.Elicitation != nil
		switch {
		case form && selected == lastRow(card.request, current):
			// A declined form sends no draft, so a later form must not take it.
			m.input.textInput.SetValue("")
			m, cmd := m.sendAnswers(index, models.QuestionAnswers{Decline: true})
			return m, cmd, true
		case form && selected == lastRow(card.request, current)-1 && current.Optional:
			// The Skip row of an optional field. A draft is that field's value.
			m.input.textInput.SetValue("")
			m, cmd := m.answerStep(index, models.ToolQuestionAnswer{QuestionID: current.ID})
			return m, cmd, true
		case form && current.Input != nil && draft != "" && (card.noting || card.request.AgentName == ""):
			value := m.input.textInput.Value()
			m.input.textInput.SetValue("")
			m, cmd := m.answerStep(index, models.ToolQuestionAnswer{QuestionID: current.ID, Value: value})
			return m, cmd, true
		case form && current.Input != nil && card.request.AgentName != "" && !card.noting && draft == "" && selected == len(current.Options):
			// A background agent's field takes text after enter.
			card.noting = true
			m.renderCards()
			return m, nil, true
		case draft == "" && len(current.Defaults) > 0 && (current.Input != nil || (!card.noting && !card.moved)):
			m, cmd := m.answerStep(index, question.Parse(current, draft, form))
			return m, cmd, true
		case form && draft == "" && current.Input != nil:
			// The Value row of a field with no default waits for its value.
			return m, nil, true
		case draft != "" && !card.noting && card.request.AgentName != "" &&
			len(question.Parse(current, draft, form).OptionLabels) == 0:
			// A background agent's questions take answers only on the card;
			// the draft is the next chat message.
			return m, nil, false
		case draft != "":
			m.input.textInput.SetValue("")
			if card.noting {
				m, cmd := m.answerStep(index, models.ToolQuestionAnswer{QuestionID: current.ID, UserNote: draft})
				return m, cmd, true
			}
			if answer := question.Parse(current, draft, form); len(answer.OptionLabels) > 0 {
				m, cmd := m.answerStep(index, answer)
				return m, cmd, true
			}
			m, cmd := m.sendAnswers(index, models.QuestionAnswers{Message: draft})
			return m, cmd, true
		case card.noting:
			return m, nil, true
		case selected == len(current.Options):
			card.noting = true
			m.renderCards()
			return m, nil, true
		default:
			m, cmd := m.answerStep(index, models.ToolQuestionAnswer{QuestionID: current.ID, OptionLabels: []string{current.Options[selected].Label}})
			return m, cmd, true
		}
	}
	return m, nil, false
}
